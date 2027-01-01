"""The feed query, keyset pagination, seen-state, and the HTMX views."""

from __future__ import annotations

import html
import re
from datetime import date, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import UserJournalSubscription
from apps.catalog.models import Journal, Specialty, SpecialtyJournal
from apps.feed import services
from apps.feed.filters import FeedFilters
from apps.feed.models import FeaturedPaper, UserPaperState
from apps.papers.models import Paper, PaperSpecialty, PaperSummary
from engine.featured import week_start_for

pytestmark = pytest.mark.django_db

User = get_user_model()


@pytest.fixture
def cardiology():
    return Specialty.objects.create(slug="cardiology", name="Cardiology")


@pytest.fixture
def circulation(cardiology):
    j = Journal.objects.create(
        slug="circulation", pubmed_name="Circulation", display_name="Circulation", short_name="Circ"
    )
    SpecialtyJournal.objects.create(specialty=cardiology, journal=j)
    return j


@pytest.fixture
def nejm(cardiology):
    j = Journal.objects.create(
        slug="nejm", pubmed_name="NEJM", display_name="NEJM", short_name="NEJM", is_general=True
    )
    return j


def make_user(email: str, specialty: Specialty):
    """An onboarded user.

    Setting up a specialty makes the fixture representative of a configured
    reader whose personalised feed has content to assert against.
    """
    u = User.objects.create_user(email=email, password="pw12345!")
    u.profile.specialty = specialty
    u.profile.onboarding_completed_at = "2026-01-01T00:00:00Z"
    u.profile.save()
    return u


@pytest.fixture
def user(cardiology):
    return make_user("reader@example.com", cardiology)


def make_paper(pmid: str, *, journal: Journal, feed_date: date, **kwargs) -> Paper:
    defaults = {
        "title": f"Paper {pmid}",
        "abstract": "x" * 250,
        "journal": journal,
        "journal_name_raw": journal.display_name,
        "entrez_date": feed_date,
        "feed_date": feed_date,
        "category": Paper.Category.STANDARD,
        "summary_status": Paper.SummaryStatus.OK,
        "is_visible": True,
    }
    defaults.update(kwargs)
    paper = Paper.objects.create(pmid=pmid, **defaults)
    PaperSummary.objects.create(
        paper=paper,
        study_type="RCT",
        context="context",
        finding="finding",
        so_what="so what",
        tags=["Tag"],
        model_name="fake",
        prompt_version="v1",
    )
    return paper


def subscribe(user, *journals: Journal) -> None:
    for j in journals:
        UserJournalSubscription.objects.get_or_create(user=user, journal=j)


# ---------------------------------------------------------------- feed_queryset filtering


def test_specialty_journal_papers_included_regardless_of_topic(user, circulation, cardiology):
    subscribe(user, circulation)
    paper = make_paper(
        "1", journal=circulation, feed_date=date(2026, 7, 20), title="Something unrelated"
    )
    assert paper in list(services.feed_queryset(user))


def test_general_journal_paper_excluded_without_specialty_match(user, nejm, cardiology):
    subscribe(user, nejm)
    make_paper("1", journal=nejm, feed_date=date(2026, 7, 20))  # no PaperSpecialty link
    assert list(services.feed_queryset(user)) == []


def test_general_journal_paper_included_with_specialty_match(user, nejm, cardiology):
    subscribe(user, nejm)
    paper = make_paper("1", journal=nejm, feed_date=date(2026, 7, 20))
    PaperSpecialty.objects.create(paper=paper, specialty=cardiology, relevance="topical_match")
    assert paper in list(services.feed_queryset(user))


def test_unsubscribed_journal_is_excluded(user, circulation):
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    assert list(services.feed_queryset(user)) == []


def test_invisible_or_unsummarised_papers_are_excluded(user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_visible=False)
    make_paper(
        "2",
        journal=circulation,
        feed_date=date(2026, 7, 20),
        summary_status=Paper.SummaryStatus.PENDING,
    )
    assert list(services.feed_queryset(user)) == []


def test_dismissed_papers_are_hard_hidden(user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    UserPaperState.objects.create(user=user, paper=paper, dismissed_at="2026-07-20T00:00:00Z")
    assert list(services.feed_queryset(user)) == []


def test_ordering_is_recency_then_priority(user, circulation):
    subscribe(user, circulation)
    older = make_paper("1", journal=circulation, feed_date=date(2026, 7, 18))
    newer_standard = make_paper("2", journal=circulation, feed_date=date(2026, 7, 20))
    newer_priority = make_paper(
        "3", journal=circulation, feed_date=date(2026, 7, 20), is_priority_study=True
    )
    ordered = list(services.feed_queryset(user))
    assert ordered == [newer_priority, newer_standard, older]


# ---------------------------------------------------------------- keyset pagination


def test_keyset_pagination_over_tied_dates_has_no_duplicates_or_gaps(user, circulation):
    subscribe(user, circulation)
    same_day = date(2026, 7, 20)
    papers = [make_paper(str(i), journal=circulation, feed_date=same_day) for i in range(55)]

    week = services.get_feed_page(user, page_size=20).weeks[0]
    seen = [p.id for p in week.papers]
    shown = [week.shown]
    while week.next_cursor:
        week = services.get_week(
            user, same_day, filters=FeedFilters(cursor=week.next_cursor), page_size=20
        )
        seen += [p.id for p in week.papers]
        shown.append(week.shown)
        assert week.total == 55

    assert len(seen) == 55
    assert set(seen) == {p.id for p in papers}
    assert shown == [20, 40, 55]


def test_unseen_toggle_excludes_papers_the_reader_opened(user, circulation):
    subscribe(user, circulation)
    seen = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    make_paper("2", journal=circulation, feed_date=date(2026, 7, 19))
    UserPaperState.objects.create(user=user, paper=seen, opened_at="2026-07-20T00:00:00Z")

    page = services.get_feed_page(user, filters=FeedFilters(tab="unseen"))
    assert [p.pmid for p in page.papers] == ["2"]


# ---------------------------------------------------------------- seen state


def test_unseen_feed_load_is_a_pure_read(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    first = client.get(reverse("feed:list"), {"tab": "unseen"})
    second = client.get(reverse("feed:list"), {"tab": "unseen"})

    assert paper.title.encode() in first.content
    assert paper.title.encode() in second.content
    assert not UserPaperState.objects.filter(user=user, paper=paper).exists()


# ---------------------------------------------------------------- feed view


def _feed_query_count(client, user) -> int:
    client.force_login(user)
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(reverse("feed:list"))
    assert response.status_code == 200
    return len(ctx.captured_queries)


def test_feed_view_query_count_is_bounded(client, user, circulation):
    """Nine queries, none of them per-card and none of them per-week.

    session, user, profile (middleware), the feed page itself, the week-count
    aggregate behind the group headings, the UserPaperState lookup, the
    feed_last_viewed_at update, and this week's featured picks. The ceiling keeps
    headroom for one more so a library upgrade doesn't fail the build
    spuriously; the properties that actually matter are asserted below.

    The aggregate raised this from seven when week grouping landed. It is one
    query bounded to the weeks the page already spans, not one per heading —
    which is what the two invariance tests below exist to hold it to.
    """
    subscribe(user, circulation)
    for i in range(5):
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20) - timedelta(days=i))

    count = _feed_query_count(client, user)
    assert count <= 9


def test_feed_view_query_count_does_not_scale_with_page_size(client, cardiology, circulation):
    """The N+1 guard. A fixed ceiling drifts; invariance to page size does not.

    This is the assertion worth more than fifty unit tests: the moment a
    template tweak reaches through a card into paper.journal or paper.summary
    without select_related, the 30-card count diverges from the 3-card count.
    """
    small = make_user("small@example.com", cardiology)
    large = make_user("large@example.com", cardiology)
    subscribe(small, circulation)
    subscribe(large, circulation)

    for i in range(30):
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20) - timedelta(days=i))

    with override_settings(FEED_WEEK_PAGE_SIZE=3):
        few = _feed_query_count(client, small)
    with override_settings(FEED_WEEK_PAGE_SIZE=30):
        many = _feed_query_count(client, large)

    assert few == many, f"{few} queries for 3 cards but {many} for 30 — an N+1 crept in"


def test_feed_view_query_count_does_not_scale_with_the_number_of_weeks(
    client, cardiology, circulation
):
    """The N+1 guard for grouping, on the axis grouping actually introduced.

    Same page size, same card count, same everything except how many week
    headings the page ends up drawing. The moment counts are fetched per heading
    instead of in one bounded aggregate, these diverge.
    """
    # Separate journals, so each reader sees only their own papers and the two
    # feeds differ in nothing but how many weeks the same 8 cards fall across.
    other = Journal.objects.create(
        slug="jacc", pubmed_name="JACC", display_name="JACC", short_name="JACC"
    )
    SpecialtyJournal.objects.create(specialty=cardiology, journal=other)

    one_week = make_user("oneweek@example.com", cardiology)
    eight_weeks = make_user("eightweeks@example.com", cardiology)
    subscribe(one_week, circulation)
    subscribe(eight_weeks, other)

    for i in range(8):
        make_paper(f"same-{i}", journal=circulation, feed_date=date(2026, 7, 20))
        make_paper(f"spread-{i}", journal=other, feed_date=date(2026, 7, 20) - timedelta(weeks=i))

    packed = _feed_query_count(client, one_week)
    spread = _feed_query_count(client, eight_weeks)

    assert packed == spread, (
        f"{packed} queries for 1 week but {spread} for 8 — a per-week query crept in"
    )


def test_feed_view_renders_cards(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="A notable finding")
    client.force_login(user)
    response = client.get(reverse("feed:list"))
    assert b"A notable finding" in response.content


def test_feed_includes_an_accessible_back_to_top_control(client, user):
    client.force_login(user)

    response = client.get(reverse("feed:list"))

    assert b"data-back-to-top" in response.content
    assert b'aria-label="Back to top"' in response.content
    assert b'title="Back to top" hidden' in response.content


def test_signed_in_feed_includes_progressive_tab_navigation(client, user, circulation):
    """The normal hrefs remain, but JavaScript can swap and cache these tabs."""
    subscribe(user, circulation)
    client.force_login(user)

    response = client.get(reverse("feed:list"))

    assert b'data-navigation-user="' in response.content
    assert b'id="app-main"' in response.content
    assert b'id="bottom-nav"' in response.content
    assert response.content.count(b"data-tab-nav") >= 8  # bottom navigation and drawer


def test_two_specialties_see_genuinely_different_feeds(client, cardiology, circulation):
    gp = Specialty.objects.create(slug="gp", name="GP")
    gp_journal = Journal.objects.create(
        slug="bmj", pubmed_name="BMJ", display_name="BMJ", short_name="BMJ"
    )
    SpecialtyJournal.objects.create(specialty=gp, journal=gp_journal)

    cardiologist = make_user("cardio@example.com", cardiology)
    subscribe(cardiologist, circulation)

    gp_doctor = make_user("gp@example.com", gp)
    subscribe(gp_doctor, gp_journal)

    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Cardiology paper")
    make_paper("2", journal=gp_journal, feed_date=date(2026, 7, 20), title="GP paper")

    client.force_login(cardiologist)
    resp = client.get(reverse("feed:list"))
    assert b"Cardiology paper" in resp.content
    assert b"GP paper" not in resp.content

    client.force_login(gp_doctor)
    resp = client.get(reverse("feed:list"))
    assert b"GP paper" in resp.content
    assert b"Cardiology paper" not in resp.content


# ---------------------------------------------------------------- week grouping


def feature(paper: Paper, specialty: Specialty, *, week_start: date) -> FeaturedPaper:
    return FeaturedPaper.objects.create(
        paper=paper, specialty=specialty, week_start=week_start, rank=1, score=1.0
    )


def test_a_week_count_is_the_whole_week_not_just_the_page(user, circulation):
    """The entire reason the heading needs an aggregate rather than len().

    A heading that counted the page would read "(5)" above a week holding 25 and
    change every time the reader scrolled.
    """
    subscribe(user, circulation)
    for i in range(25):
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 22))

    page = services.get_feed_page(user, page_size=5)

    assert len(page.weeks) == 1
    assert len(page.weeks[0].papers) == 5
    assert page.weeks[0].total == 25


def test_week_counts_survive_an_already_ordered_queryset(user, circulation):
    """The silent one: ORDER BY columns get folded into the GROUP BY.

    Handed a queryset already carrying the feed's
    (-feed_date, -is_priority_study, -id), the aggregate groups by the paper
    itself and reports 1 for every week — no error, and correct-looking in any
    fixture where each week holds a single paper. Three papers in one week with
    mixed priority flags is what makes the failure visible.

    get_feed_page passes the unordered queryset, so this asserts the guard
    inside week_counts rather than the path that happens to avoid it.
    """
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_priority_study=True)
    make_paper("2", journal=circulation, feed_date=date(2026, 7, 21))
    make_paper("3", journal=circulation, feed_date=date(2026, 7, 22), is_priority_study=True)

    ordered = services.filtered_queryset(user, FeedFilters()).order_by(*services.FEED_SORT.order_by)
    totals = services.week_counts(ordered, date_field="feed_date")

    assert totals == [(week_start_for(date(2026, 7, 20)), 3)]
    # ...and the same total reaches the heading through the real code path.
    assert services.get_feed_page(user).weeks[0].total == 3


def test_week_counts_are_not_split_by_the_featured_annotation(user, circulation, cardiology):
    """feed_queryset annotates is_featured; values() must mask it out of GROUP BY.

    If it ever leaks, each week splits into a featured and a non-featured row
    and every count silently halves.
    """
    subscribe(user, circulation)
    starred = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    make_paper("2", journal=circulation, feed_date=date(2026, 7, 21))
    feature(starred, cardiology, week_start=date(2026, 7, 27))

    page = services.get_feed_page(user)

    assert len(page.weeks) == 1
    assert page.weeks[0].total == 2


def test_the_python_week_label_and_the_sql_week_bucket_agree(user, circulation):
    """week_start_for() names the heading; date_trunc('week') fills the count.

    A one-week drift between them would file a correct total under the wrong
    heading, and it would first show up at a year boundary rather than in
    everyday data.
    """
    subscribe(user, circulation)
    days = [date(2026, 12, 28), date(2027, 1, 1), date(2027, 1, 4), date(2027, 1, 10)]
    for i, day in enumerate(days):
        make_paper(str(i), journal=circulation, feed_date=day)

    page = services.get_feed_page(user)

    assert {group.week_start for group in page.weeks} == {week_start_for(day) for day in days}
    # 28 Dec and 1 Jan are the same Monday; 4 Jan and 10 Jan are the next one.
    assert {group.total for group in page.weeks} == {2}


def test_a_week_count_respects_the_design_filter(user, circulation):
    """A heading reading (5) that opens on 2 trials is a bug report."""
    subscribe(user, circulation)
    for i in range(5):
        paper = make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20))
        if i >= 2:
            PaperSummary.objects.filter(paper=paper).update(study_type="Cohort")

    page = services.get_feed_page(user, filters=FeedFilters(designs=("rct",)))

    assert len(page.weeks) == 1
    assert page.weeks[0].total == 2


def test_a_week_count_respects_the_unseen_tab(user, circulation):
    """Unseen thins a week as you read it, and the heading has to keep up."""
    subscribe(user, circulation)
    papers = [
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20)) for i in range(4)
    ]
    for paper in papers[:3]:
        UserPaperState.objects.create(user=user, paper=paper, opened_at="2026-07-21T00:00:00Z")

    page = services.get_feed_page(user, filters=FeedFilters(tab="unseen"))

    assert len(page.weeks) == 1
    assert page.weeks[0].total == 1


def test_a_week_with_nothing_in_it_gets_no_heading(user, circulation):
    """Empty weeks fall out of the GROUP BY rather than showing up as "(0)".

    A gap under a narrow filter should thin the list, not pad it with rows that
    open onto nothing.
    """
    subscribe(user, circulation)
    make_paper("recent", journal=circulation, feed_date=date(2026, 7, 22))
    # Nothing at all in the weeks between, then one much older paper.
    make_paper("old", journal=circulation, feed_date=date(2026, 6, 3))

    page = services.get_feed_page(user)

    assert [g.week_start for g in page.weeks] == [date(2026, 7, 20), date(2026, 6, 1)]
    assert all(g.total == 1 for g in page.weeks)


def test_a_tampered_cursor_starts_the_week_again(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 22))
    client.force_login(user)

    for junk in ("not-base64!!", "eyJub3QiOiAiYSBjdXJzb3IifQ==", "///"):
        resp = open_week(client, "2026-07-20", cursor=junk)
        assert b"Paper 1" in resp.content


def test_weeks_are_grouped_by_the_active_sort_field(user, circulation):
    """Grouping on feed_date under sort=pub would produce non-monotonic headings."""
    subscribe(user, circulation)
    make_paper(
        "1",
        journal=circulation,
        feed_date=date(2026, 7, 20),
        pub_date=date(2026, 6, 1),
        pub_sort_date=date(2026, 6, 1),
    )

    by_feed = services.get_feed_page(user, filters=FeedFilters(sort="feed"))
    by_pub = services.get_feed_page(user, filters=FeedFilters(sort="pub"))

    assert by_feed.weeks[0].week_start == week_start_for(date(2026, 7, 20))
    assert by_pub.weeks[0].week_start == week_start_for(date(2026, 6, 1))


def test_every_week_is_listed_and_only_the_newest_arrives_with_papers(user, circulation):
    """A busy week must not hide the ones before it, nor bring all its papers."""
    subscribe(user, circulation)
    for week in range(4):
        for i in range(5):
            day = date(2026, 7, 22) - timedelta(weeks=week)
            make_paper(f"{week}-{i}", journal=circulation, feed_date=day)

    page = services.get_feed_page(user, page_size=3)

    assert [group.total for group in page.weeks] == [5, 5, 5, 5]
    assert [group.shown for group in page.weeks] == [3, 0, 0, 0]
    assert page.weeks[0].next_cursor
    assert not any(group.next_cursor for group in page.weeks[1:])


def test_quiet_weeks_open_together_while_they_fit_whole(user, circulation):
    """Early on a Monday the newest week is nearly empty, and it can't be all
    there is to read. A week that would be cut short waits to be opened."""
    subscribe(user, circulation)
    for week, size in enumerate([2, 3, 9, 1]):
        for i in range(size):
            day = date(2026, 7, 22) - timedelta(weeks=week)
            make_paper(f"{week}-{i}", journal=circulation, feed_date=day)

    page = services.get_feed_page(user, page_size=10)

    assert [group.shown for group in page.weeks] == [2, 3, 0, 0]
    assert not any(group.next_cursor for group in page.weeks)


def test_opening_a_week_brings_only_that_week(user, circulation):
    subscribe(user, circulation)
    for i, day in enumerate([12, 13, 19, 20]):  # Sunday, Monday, Sunday, Monday
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, day))

    week = services.get_week(user, date(2026, 7, 13))

    assert [paper.pmid for paper in week.papers] == ["2", "1"]
    assert (week.total, week.shown, week.next_cursor) == (2, 2, None)


def test_the_featured_tab_labels_weeks_by_the_papers_own_dates(user, circulation, cardiology):
    """A selection run is stamped a week ahead of the papers it selected.

    gather_candidates takes feed_date in [week_start - 7d, week_start), so a run
    stamped 3 Aug holds papers dated 27 Jul-2 Aug. Labelling headings from
    FeaturedPaper.week_start would print a date the cards underneath contradict.
    """
    subscribe(user, circulation)
    picked = make_paper("1", journal=circulation, feed_date=date(2026, 7, 29))
    feature(picked, cardiology, week_start=date(2026, 8, 3))

    page = services.get_feed_page(user, filters=FeedFilters(tab="featured"))

    assert [p.pmid for p in page.papers] == ["1"]
    assert page.weeks[0].week_start == date(2026, 7, 27)  # the paper's week
    assert page.weeks[0].week_start != date(2026, 8, 3)  # not the run's stamp


def test_the_featured_tab_groups_without_a_specialty_costing_a_query(user, circulation):
    """No specialty means no featured picks — and none() must not hit the DB."""
    user.profile.specialty = None
    user.profile.save()
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))

    with CaptureQueriesContext(connection) as ctx:
        page = services.get_feed_page(user, filters=FeedFilters(tab="featured"))

    assert page.papers == []
    assert page.weeks == []
    assert ctx.captured_queries == []


def open_week(client, week: str, **params):
    return client.get(
        reverse("feed:week"), {"week": week, **params}, headers={"HX-Request": "true"}
    )


def test_the_feed_renders_a_heading_per_week_with_its_total(client, user, circulation):
    subscribe(user, circulation)
    for i in range(3):
        make_paper(f"a{i}", journal=circulation, feed_date=date(2026, 7, 22))
    make_paper("b", journal=circulation, feed_date=date(2026, 7, 15))
    client.force_login(user)

    with override_settings(FEED_WEEK_PAGE_SIZE=2):
        body = client.get(reverse("feed:list")).content.decode()

    assert body.count("data-week-toggle") == 2
    assert '<span class="week-count">3 papers</span>' in body
    assert '<span class="week-count">1 paper</span>' in body
    assert "2 of 3 papers shown" in body
    assert "Show 1 more" in body
    # The closed week arrives without its paper, and with the way to get it.
    assert "Paper b" not in body
    assert body.count('aria-expanded="false"') == 1
    assert 'hx-get="/feed/week/?week=2026-07-13"' in body


def test_opening_a_week_and_asking_for_more_keeps_the_filter(client, user, circulation):
    subscribe(user, circulation)
    for i in range(5):
        paper = make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 22))
        if i == 0:
            PaperSummary.objects.filter(paper=paper).update(study_type="Guideline")
    client.force_login(user)

    with override_settings(FEED_WEEK_PAGE_SIZE=3):
        first = open_week(client, "2026-07-20", design="rct").content.decode()
        more = html.unescape(re.search(r'hx-get="([^"]+)"', first.split("week-more", 1)[1])[1])
        second = client.get(more, headers={"HX-Request": "true"}).content.decode()

    assert "design=rct" in more
    assert "3 of 4 papers shown" in first
    assert re.findall(r"Paper (\d)</a>", first + second) == ["4", "3", "2", "1"]
    assert "week-more" not in second


def test_a_week_that_has_emptied_says_so(client, user, circulation):
    """Opened from a page that is out of date: every paper dismissed since."""
    client.force_login(user)
    assert b"Nothing left to read in this week." in open_week(client, "2026-07-20").content


def test_a_week_address_is_checked_and_never_a_page_of_its_own(client, user):
    client.force_login(user)
    assert open_week(client, "last-week").status_code == 404
    assert client.get(reverse("feed:week"), {"week": "2026-07-20"}).status_code == 302


def test_weeks_from_long_ago_sit_behind_one_more_tap(client, user, circulation):
    subscribe(user, circulation)
    for week in range(12):
        day = date(2026, 7, 22) - timedelta(weeks=week)
        make_paper(str(week), journal=circulation, feed_date=day)
    client.force_login(user)

    with override_settings(FEED_WEEK_PAGE_SIZE=1):
        body = client.get(reverse("feed:list")).content.decode()

    assert body.count("data-week-toggle") == 12
    assert "Show 3 older weeks" in body


def test_filters_combine_study_designs_and_are_counted(client, user, circulation):
    subscribe(user, circulation)
    for i, kind in enumerate(["RCT", "Guideline", "Retrospective cohort", "Case report"]):
        paper = make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 22))
        PaperSummary.objects.filter(paper=paper).update(study_type=kind)
    client.force_login(user)
    chosen = {"design": ["cohort", "rct", "nonsense"]}

    body = client.get(reverse("feed:list"), chosen).content.decode()

    assert sorted(re.findall(r"Paper (\d)</a>", body)) == ["0", "2"]
    assert "<span>RCT, Cohort</span>" in body
    assert client.get(reverse("feed:count"), chosen).json() == {"count": 2}
    assert client.get(reverse("feed:count")).json() == {"count": 4}


def test_the_saved_list_renders_without_week_headings(client, user, circulation):
    """Saved is ordered by when you saved it, so feed-date weeks would misorder."""
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    UserPaperState.objects.create(user=user, paper=paper, saved_at="2026-07-21T00:00:00Z")
    client.force_login(user)

    resp = client.get(reverse("feed:read_later"))

    assert b"Paper 1" in resp.content
    assert b"week-header" not in resp.content
    assert b"data-week=" not in resp.content


def test_saved_area_has_saved_and_liked_subtabs(client, user):
    client.force_login(user)

    saved = client.get(reverse("feed:read_later"))
    liked = client.get(reverse("feed:liked"))

    assert saved.status_code == 200
    assert liked.status_code == 200
    assert b'href="/feed/read-later/"' in saved.content
    assert b'href="/feed/liked/"' in saved.content
    assert saved.content.count(b"segmented-item is-selected") == 1
    assert liked.content.count(b"segmented-item is-selected") == 1
    assert b'aria-current="page"\n      href="/feed/read-later/"' in saved.content
    assert b'aria-current="page"\n      href="/feed/liked/"' in liked.content


def test_liked_subtab_shows_liked_papers_not_merely_saved_papers(client, user, circulation):
    liked = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Liked paper")
    saved_only = make_paper(
        "2", journal=circulation, feed_date=date(2026, 7, 20), title="Saved only paper"
    )
    UserPaperState.objects.create(user=user, paper=liked, liked_at="2026-07-21T12:00:00Z")
    UserPaperState.objects.create(user=user, paper=saved_only, saved_at="2026-07-21T13:00:00Z")
    client.force_login(user)

    resp = client.get(reverse("feed:liked"))

    assert b"Liked paper" in resp.content
    assert b"Saved only paper" not in resp.content
    assert b"week-header" not in resp.content


def test_empty_liked_subtab_has_a_liked_specific_empty_state(client, user):
    client.force_login(user)

    resp = client.get(reverse("feed:liked"))

    assert b"No liked papers yet" in resp.content
    assert b"Tap the heart on any paper and it will appear here." in resp.content


def test_a_later_empty_page_does_not_inject_an_empty_state(client, user, circulation):
    """The sentinel replaces itself, so a stray empty state would land mid-feed."""
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    stale = services.encode_cursor(make_paper("2", journal=circulation, feed_date=date(2020, 1, 1)))
    resp = client.get(reverse("feed:list"), {"cursor": stale})

    assert b"empty-state" not in resp.content


def test_an_empty_feed_produces_no_weeks_and_costs_no_aggregate(user, circulation):
    """No papers means nothing to count — and no query to count it with."""
    subscribe(user, circulation)

    with CaptureQueriesContext(connection) as ctx:
        page = services.get_feed_page(user)

    assert page.weeks == []
    assert not any("DATE_TRUNC" in q["sql"].upper() for q in ctx.captured_queries)


# ---------------------------------------------------------------- save/like/dismiss


def test_toggle_save_moves_a_card_to_read_later(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    resp = client.get(reverse("feed:read_later"))
    assert paper.pmid.encode() not in resp.content or b"Nothing saved yet" in resp.content

    client.post(reverse("feed:toggle_save", args=[paper.pmid]))
    state = UserPaperState.objects.get(user=user, paper=paper)
    assert state.saved_at is not None

    resp = client.get(reverse("feed:read_later"))
    assert b"Paper 1" in resp.content


def test_toggle_save_is_a_toggle(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    client.post(reverse("feed:toggle_save", args=[paper.pmid]))
    assert UserPaperState.objects.get(paper=paper).saved_at is not None

    client.post(reverse("feed:toggle_save", args=[paper.pmid]))
    assert UserPaperState.objects.get(paper=paper).saved_at is None


def test_toggle_like(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)
    client.post(reverse("feed:toggle_like", args=[paper.pmid]))
    assert UserPaperState.objects.get(paper=paper).liked_at is not None

    liked = client.get(reverse("feed:liked"))
    assert b"Paper 1" in liked.content
    assert b'data-cache-invalidate="feed liked"' in liked.content


def test_dismiss_removes_paper_from_feed(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    client.post(reverse("feed:dismiss", args=[paper.pmid]))
    assert UserPaperState.objects.get(paper=paper).dismissed_at is not None

    resp = client.get(reverse("feed:list"))
    assert b"Paper 1" not in resp.content


# ---------------------------------------------------------------- search


def test_search_finds_a_paper_by_title(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Colchicine after MI")
    make_paper("2", journal=circulation, feed_date=date(2026, 7, 19), title="Unrelated study")
    client.force_login(user)

    resp = client.get(reverse("feed:search"), {"q": "colchicine"})
    assert resp.status_code == 200
    assert b"Colchicine after MI" in resp.content
    assert b"Unrelated study" not in resp.content


def test_search_finds_separated_partial_title_terms(client, user, circulation):
    subscribe(user, circulation)
    make_paper(
        "1",
        journal=circulation,
        feed_date=date(2026, 7, 20),
        title="Colchicine treatment after acute myocardial infarction",
    )
    make_paper(
        "2",
        journal=circulation,
        feed_date=date(2026, 7, 19),
        title="Colchicine in chronic coronary disease",
    )
    client.force_login(user)

    resp = client.get(reverse("feed:search"), {"q": "colch acute myo"})
    assert b"Colchicine treatment after acute myocardial infarction" in resp.content
    assert b"Colchicine in chronic coronary disease" not in resp.content


def test_search_finds_a_paper_by_pmid(client, user, circulation):
    subscribe(user, circulation)
    make_paper("42508842", journal=circulation, feed_date=date(2026, 7, 20), title="Findable by ID")
    client.force_login(user)

    resp = client.get(reverse("feed:search"), {"q": "42508842"})
    assert b"Findable by ID" in resp.content


def test_search_is_scoped_to_the_readers_subscriptions(client, user, circulation, nejm, cardiology):
    """A paper in a journal the reader never subscribed to must not leak into search."""
    subscribe(user, circulation)
    make_paper("1", journal=nejm, feed_date=date(2026, 7, 20), title="Unsubscribed journal paper")
    client.force_login(user)

    resp = client.get(reverse("feed:search"), {"q": "Unsubscribed"})
    assert b"Unsubscribed journal paper" not in resp.content


def test_search_with_no_query_shows_no_results(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Should not appear")
    client.force_login(user)

    resp = client.get(reverse("feed:search"))
    assert resp.status_code == 200
    assert b"Should not appear" not in resp.content


def test_selecting_a_search_result_adds_it_to_recent_searches(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper(
        "1", journal=circulation, feed_date=date(2026, 7, 20), title="Recent search paper"
    )
    client.force_login(user)

    results = client.get(reverse("feed:search"), {"q": "Recent"})
    assert f"{reverse('paper_detail', args=[paper.pmid])}?from=search".encode() in results.content

    client.get(reverse("paper_detail", args=[paper.pmid]), {"from": "search"})
    assert UserPaperState.objects.get(user=user, paper=paper).searched_at is not None

    history = client.get(reverse("feed:search"))
    assert b"Recent searches" in history.content
    assert b"Recent search paper" in history.content


def test_recent_searches_are_private_to_the_reader(client, user, circulation, cardiology):
    paper = make_paper(
        "1", journal=circulation, feed_date=date(2026, 7, 20), title="Private search paper"
    )
    other_user = make_user("other@example.com", cardiology)
    UserPaperState.objects.create(user=other_user, paper=paper, searched_at="2026-07-20T12:00:00Z")
    client.force_login(user)

    resp = client.get(reverse("feed:search"))
    assert b"Private search paper" not in resp.content


def test_recent_searches_are_newest_first(client, user, circulation):
    older = make_paper("1", journal=circulation, feed_date=date(2026, 7, 19), title="Older search")
    newer = make_paper("2", journal=circulation, feed_date=date(2026, 7, 20), title="Newer search")
    UserPaperState.objects.create(user=user, paper=older, searched_at="2026-07-20T10:00:00Z")
    UserPaperState.objects.create(user=user, paper=newer, searched_at="2026-07-20T11:00:00Z")
    client.force_login(user)

    body = client.get(reverse("feed:search")).content
    assert body.index(b"Newer search") < body.index(b"Older search")


# ---------------------------------------------------------------- public paper detail


def test_public_paper_detail_is_visible_without_login(client, circulation):
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Public note")
    resp = client.get(reverse("paper_detail", args=[paper.pmid]))
    assert resp.status_code == 200
    assert b"Public note" in resp.content
    assert b"Written by AI from the PubMed abstract" in resp.content


def test_public_paper_detail_404s_for_unsummarised_paper(client, circulation):
    paper = make_paper(
        "1",
        journal=circulation,
        feed_date=date(2026, 7, 20),
        summary_status=Paper.SummaryStatus.PENDING,
    )
    PaperSummary.objects.filter(paper=paper).delete()
    resp = client.get(reverse("paper_detail", args=[paper.pmid]))
    assert resp.status_code == 404


def test_public_paper_detail_does_not_render_the_raw_abstract(client, circulation):
    paper = make_paper(
        "1",
        journal=circulation,
        feed_date=date(2026, 7, 20),
        abstract="THIS RAW ABSTRACT TEXT MUST NEVER APPEAR " * 5,
    )
    resp = client.get(reverse("paper_detail", args=[paper.pmid]))
    assert b"THIS RAW ABSTRACT TEXT MUST NEVER APPEAR" not in resp.content


# ---------------------------------------------------------------- hardening


def test_malformed_cursor_falls_back_to_the_first_page(client, user, circulation):
    """A cursor is a query param, so it arrives tampered with and truncated."""
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Still here")
    client.force_login(user)

    for junk in ("not-base64!!", "", "eyJub3QiOiAiYSBjdXJzb3IifQ==", "///"):
        resp = client.get(reverse("feed:list"), {"cursor": junk})
        assert resp.status_code == 200
        assert b"Still here" in resp.content


def test_decode_cursor_returns_none_rather_than_raising():
    assert services.decode_cursor("not-base64!!") is None
    assert services.decode_cursor("eyJub3QiOiAiYSBjdXJzb3IifQ==") is None


def test_share_page_is_reachable_midway_through_onboarding(client, cardiology, circulation):
    """The share link is the growth loop; onboarding must not swallow it."""
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), title="Shared note")
    half_done = User.objects.create_user(email="half@example.com", password="pw12345!")
    assert half_done.profile.onboarding_completed_at is None
    client.force_login(half_done)

    resp = client.get(reverse("paper_detail", args=[paper.pmid]))
    assert resp.status_code == 200
    assert b"Shared note" in resp.content


def test_opening_the_share_page_records_opened_at(client, user, circulation):
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)
    client.get(reverse("paper_detail", args=[paper.pmid]))
    assert UserPaperState.objects.get(user=user, paper=paper).opened_at is not None


@pytest.mark.parametrize(
    ("origin", "tab", "label", "back_url"),
    [
        (None, "feed", "Feed", "/feed/"),
        ("search", "search", "Search", "/feed/search/"),
        ("recent", "search", "Search", "/feed/search/"),
        ("saved", "saved", "Saved", "/feed/read-later/"),
        ("liked", "saved", "Liked", "/feed/liked/"),
        ("nonsense", "feed", "Feed", "/feed/"),
    ],
)
def test_a_paper_opened_in_the_app_keeps_the_tab_it_came_from(
    client, user, circulation, origin, tab, label, back_url
):
    """The back button names the screen underneath, and that tab stays lit."""
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    params = {"from": origin} if origin else {}
    resp = client.get(reverse("paper_detail", args=[paper.pmid]), params)

    assert resp.context["active_tab"] == tab
    assert b'id="nav-bar"' in resp.content
    assert b'id="bottom-nav"' in resp.content
    assert f'data-nav-back href="{back_url}" aria-label="Back to {label}"'.encode() in resp.content


def test_reopening_a_recent_search_does_not_reorder_the_history(client, user, circulation):
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)

    client.get(reverse("paper_detail", args=[paper.pmid]), {"from": "recent"})

    assert UserPaperState.objects.get(user=user, paper=paper).searched_at is None


def test_a_shared_paper_shows_no_app_chrome_to_a_visitor(client, circulation):
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    resp = client.get(reverse("paper_detail", args=[paper.pmid]))

    assert b'id="nav-bar"' not in resp.content
    assert b'id="bottom-nav"' not in resp.content
    assert reverse("account_signup").encode() in resp.content


def test_collection_cards_open_papers_from_their_collection(client, user, circulation):
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    UserPaperState.objects.create(
        user=user, paper=paper, saved_at="2026-07-20T10:00:00Z", liked_at="2026-07-20T10:00:00Z"
    )
    client.force_login(user)

    saved = client.get(reverse("feed:read_later"))
    liked = client.get(reverse("feed:liked"))

    assert b'href="/p/1/?from=saved"' in saved.content
    assert b'href="/p/1/?from=liked"' in liked.content


def test_feed_filter_sheet_marks_what_is_applied(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_rct=True)
    client.force_login(user)

    body = client.get(reverse("feed:list"), {"design": "rct"}).content.decode()

    assert re.findall(r'value="([\w-]+)" checked', body) == ["rct", "feed"]
    assert 'class="filter-summary"' in body
    assert "Show 1 paper</span>" in body


def test_invisible_paper_cannot_be_saved(client, user, circulation):
    """Posting the endpoint directly must not reach a paper pulled from the feed."""
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_visible=False)
    client.force_login(user)

    resp = client.post(reverse("feed:toggle_save", args=[paper.pmid]))
    assert resp.status_code == 404
    assert not UserPaperState.objects.filter(user=user, paper=paper).exists()


def test_new_divider_renders_once_not_per_card(client, user, circulation):
    subscribe(user, circulation)
    for i in range(3):
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20))
    user.profile.feed_last_viewed_at = "2020-01-01T00:00:00Z"  # everything is new
    user.profile.save()
    client.force_login(user)

    resp = client.get(reverse("feed:list"))
    assert resp.content.count(b"New since your last visit") == 1


def test_infinite_scroll_hangs_off_a_sentinel_not_a_card(client, user, circulation):
    """A card is not a stable anchor for the next page — it can be dismissed."""
    for i in range(4):
        paper = make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20))
        UserPaperState.objects.create(user=user, paper=paper, saved_at=timezone.now())
    client.force_login(user)

    with override_settings(FEED_PAGE_SIZE=2):
        resp = client.get(reverse("feed:read_later"))

    assert resp.content.count(b'class="feed-sentinel"') == 1
    assert b'hx-trigger="revealed"' in resp.content
    # The trigger used to ride the last <article>; no card should carry it now.
    cards = [chunk.split(b"</article>")[0] for chunk in resp.content.split(b"<article")[1:]]
    assert cards, "expected the list to render cards"
    assert not any(b"hx-trigger" in card for card in cards)


def test_a_trial_shows_one_design_badge_not_two(client, user, circulation):
    """PubMed's is_rct flag and the summariser's study_type both say "RCT"."""
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_rct=True)
    client.force_login(user)

    resp = client.get(reverse("feed:list"))
    assert resp.content.count(b'<span class="badge">RCT</span>') == 1


def test_a_paper_that_is_not_a_trial_shows_the_summarisers_design(client, user, circulation):
    subscribe(user, circulation)
    paper = make_paper("1", journal=circulation, feed_date=date(2026, 7, 20), is_rct=False)
    PaperSummary.objects.filter(paper=paper).update(study_type="Meta-analysis")
    client.force_login(user)

    resp = client.get(reverse("feed:list"))
    assert b'<span class="badge">Meta-analysis</span>' in resp.content
    assert b'<span class="badge">RCT</span>' not in resp.content


def test_read_later_paginates(client, user, circulation):
    subscribe(user, circulation)
    papers = [
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20)) for i in range(7)
    ]
    client.force_login(user)
    for paper in papers:
        client.post(reverse("feed:toggle_save", args=[paper.pmid]))

    seen: set[int] = set()
    cursor = None
    for _ in range(10):
        page = services.get_saved_page(user, cursor=cursor, page_size=3)
        seen.update(s.paper_id for s in page.states)
        if not page.next_cursor:
            break
        cursor = page.next_cursor

    assert seen == {p.id for p in papers}


def test_liked_papers_paginate(client, user, circulation):
    papers = [
        make_paper(str(i), journal=circulation, feed_date=date(2026, 7, 20)) for i in range(7)
    ]
    for index, paper in enumerate(papers):
        UserPaperState.objects.create(
            user=user, paper=paper, liked_at=f"2026-07-21T12:{index:02d}:00Z"
        )

    seen: set[int] = set()
    cursor = None
    for _ in range(10):
        page = services.get_liked_page(user, cursor=cursor, page_size=3)
        seen.update(s.paper_id for s in page.states)
        if not page.next_cursor:
            break
        cursor = page.next_cursor

    assert seen == {p.id for p in papers}


def test_liked_view_pagination_fetches_the_liked_route(client, user, circulation):
    for index in range(2):
        paper = make_paper(str(index), journal=circulation, feed_date=date(2026, 7, 20))
        UserPaperState.objects.create(
            user=user, paper=paper, liked_at=f"2026-07-21T12:0{index}:00Z"
        )
    client.force_login(user)

    with override_settings(FEED_PAGE_SIZE=1):
        resp = client.get(reverse("feed:liked"))

    assert b'hx-get="/feed/liked/?cursor=' in resp.content


# ---------------------------------------------------------------- papers on the welcome page


def test_welcome_page_shows_featured_papers_with_their_real_summaries(
    client, circulation, cardiology
):
    week = week_start_for(date(2026, 7, 20))
    featured = make_paper("1", journal=circulation, feed_date=date(2026, 7, 13))
    make_paper("2", journal=circulation, feed_date=date(2026, 7, 20), is_priority_study=True)
    feature(featured, cardiology, week_start=week)

    response = client.get(reverse("landing"))

    assert response.context["papers"] == [featured]
    assert reverse("paper_detail", args=["1"]).encode() in response.content
    assert b"so what" in response.content


def test_welcome_page_falls_back_to_the_newest_priority_studies(client, circulation):
    papers = [
        make_paper(str(n), journal=circulation, feed_date=date(2026, 7, n), is_priority_study=True)
        for n in (1, 2, 3)
    ]
    make_paper("9", journal=circulation, feed_date=date(2026, 7, 9))

    response = client.get(reverse("landing"))
    assert response.context["papers"] == [papers[2], papers[1]]


def test_welcome_page_never_shows_a_hidden_external_or_unsummarised_paper(
    client, circulation, cardiology
):
    day = date(2026, 7, 13)
    hidden = make_paper("1", journal=circulation, feed_date=day, is_visible=False)
    feature(hidden, cardiology, week_start=week_start_for(date(2026, 7, 20)))
    make_paper("2", journal=circulation, feed_date=day, is_priority_study=True, is_external=True)
    make_paper(
        "3",
        journal=circulation,
        feed_date=day,
        is_priority_study=True,
        summary_status=Paper.SummaryStatus.FAILED,
    )

    response = client.get(reverse("landing"))
    assert response.context["papers"] == []
    assert b"landing-demo" not in response.content
    assert b"Create an account" in response.content


# ---------------------------------------------------------------- featured beside the feed


def test_this_weeks_picks_sit_beside_the_feed(client, user, circulation, cardiology):
    subscribe(user, circulation)
    this_week = week_start_for(timezone.localdate())
    current = make_paper("1", journal=circulation, feed_date=this_week - timedelta(days=3))
    older = make_paper("2", journal=circulation, feed_date=this_week - timedelta(days=10))
    feature(current, cardiology, week_start=this_week)
    feature(older, cardiology, week_start=this_week - timedelta(days=7))

    assert services.featured_this_week(user) == [current]

    client.force_login(user)
    assert b"Featured this week</h2>" in client.get(reverse("feed:list")).content
    # The Featured tab already is this list.
    featured = client.get(reverse("feed:list"), {"tab": "featured"})
    assert b"Featured this week</h2>" not in featured.content


def test_picks_beside_the_feed_respect_journals_and_dismissals(user, circulation, nejm, cardiology):
    subscribe(user, circulation)
    this_week = week_start_for(timezone.localdate())
    dismissed = make_paper("1", journal=circulation, feed_date=this_week)
    unfollowed = make_paper("2", journal=nejm, feed_date=this_week)
    feature(dismissed, cardiology, week_start=this_week)
    FeaturedPaper.objects.create(
        paper=unfollowed, specialty=cardiology, week_start=this_week, rank=2, score=0.5
    )
    UserPaperState.objects.create(user=user, paper=dismissed, dismissed_at=timezone.now())

    assert services.featured_this_week(user) == []


def test_no_picks_means_no_second_column(client, user, circulation):
    subscribe(user, circulation)
    make_paper("1", journal=circulation, feed_date=date(2026, 7, 20))
    client.force_login(user)
    body = client.get(reverse("feed:list")).content
    assert b"has-rail" not in body
