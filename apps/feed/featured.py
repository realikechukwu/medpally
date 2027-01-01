"""ORM integration for the weekly featured selection."""

from __future__ import annotations

from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count

from apps.catalog.models import Specialty
from apps.papers.models import Paper, PaperSpecialty
from engine.featured import FeaturedCandidate, rank_featured

from .models import FeaturedPaper, UserPaperState


def showcase_papers(limit: int = 2) -> list[Paper]:
    """Real papers, with the summaries readers actually get, for the welcome page.

    The newest weekly featured picks, or the newest priority studies until a
    week has been picked. Empty on a fresh install, which the page allows for.
    """
    showable = Paper.objects.filter(
        is_visible=True,
        is_external=False,
        summary_status=Paper.SummaryStatus.OK,
        summary__isnull=False,
        journal__isnull=False,
    ).select_related("journal", "summary")

    # A paper can be picked for several specialties, hence the spare rows.
    picks = FeaturedPaper.objects.filter(paper__in=showable).order_by(
        "-week_start", "specialty__sort_order", "rank"
    )
    picked_ids = list(dict.fromkeys(picks.values_list("paper_id", flat=True)[: limit * 5]))[:limit]
    if picked_ids:
        by_id = showable.in_bulk(picked_ids)
        return [by_id[paper_id] for paper_id in picked_ids]
    return list(showable.filter(is_priority_study=True).order_by("-feed_date", "-id")[:limit])


def gather_candidates(specialty: Specialty, week_start: date) -> list[FeaturedCandidate]:
    """Gather the eligible week; separate aggregates avoid a reverse-FK fanout."""
    start = week_start - timedelta(days=7)
    paper_ids = PaperSpecialty.objects.filter(specialty=specialty).values("paper_id")
    excluded = FeaturedPaper.objects.filter(
        specialty=specialty, week_start__gte=week_start - timedelta(weeks=8)
    ).values("paper_id")
    papers = list(
        Paper.objects.filter(
            id__in=paper_ids,
            feed_date__gte=start,
            feed_date__lt=week_start,
            is_visible=True,
            summary_status=Paper.SummaryStatus.OK,
            is_external=False,
        )
        .exclude(id__in=excluded)
        .select_related("journal", "summary")
    )
    ids = [paper.id for paper in papers]
    likes = {
        row["paper_id"]: row["n"]
        for row in UserPaperState.objects.filter(paper_id__in=ids, liked_at__isnull=False)
        .values("paper_id")
        .annotate(n=Count("id"))
    }
    saves = {
        row["paper_id"]: row["n"]
        for row in UserPaperState.objects.filter(paper_id__in=ids, saved_at__isnull=False)
        .values("paper_id")
        .annotate(n=Count("id"))
    }
    return [
        FeaturedCandidate(
            paper_id=paper.id,
            study_type=paper.summary.study_type,
            journal_prestige=paper.journal.prestige_weight,
            likes=likes.get(paper.id, 0),
            saves=saves.get(paper.id, 0),
            feed_date=paper.feed_date,
        )
        for paper in papers
    ]


def select_featured_for_week(specialty: Specialty, week_start: date, *, dry_run: bool = False):
    selected = rank_featured(gather_candidates(specialty, week_start))
    if dry_run:
        return selected
    with transaction.atomic():
        FeaturedPaper.objects.filter(specialty=specialty, week_start=week_start).delete()
        FeaturedPaper.objects.bulk_create(
            [
                FeaturedPaper(
                    specialty=specialty,
                    paper_id=item.candidate.paper_id,
                    week_start=week_start,
                    rank=index,
                    score=item.score,
                )
                for index, item in enumerate(selected, start=1)
            ]
        )
    return selected
