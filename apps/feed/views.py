from __future__ import annotations

import re
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.common.context_processors import is_native_app
from apps.papers.models import Paper

from . import external, services
from .filters import DESIGN_LABELS, FeedFilters
from .models import UserPaperState


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


def _empty_state(filters: FeedFilters, profile) -> dict[str, str]:
    """Copy for a feed tab that came back with nothing.

    An empty tab is the only screen some readers see on day one, so it has to
    say what this tab is for and what to do next — in the reader's terms, not
    the pipeline's. Each tab fills up for a different reason and on a different
    schedule, so each gets its own wording rather than one shared apology.
    """
    if filters.tab == "featured":
        if not profile.specialty_id:
            return {
                "empty_title": "Tell us your specialty",
                "empty_body": "Featured picks are chosen one specialty at a time. "
                "Add yours and this tab fills up.",
                "empty_action_url": reverse("accounts:settings_profile"),
                "empty_action_label": "Choose your specialty",
            }
        return {
            "empty_title": "No featured picks yet",
            "empty_body": f"Every Monday we pick the strongest new {profile.specialty.name} "
            "studies. More journals on your list means more to choose from.",
            "empty_action_url": reverse("accounts:settings_journals"),
            "empty_action_label": "Add journals",
        }
    if filters.tab == "unseen":
        return {
            "empty_title": "You're all caught up",
            "empty_body": "You've opened every paper in your feed. New ones land each day.",
        }
    if filters.designs:
        return {
            "empty_title": "Nothing matches this filter",
            "empty_body": "No papers of this kind in your feed right now. "
            "Clear the filter to see everything.",
        }
    return {
        "empty_title": "Your feed is empty",
        "empty_body": "New papers land each day. Adding more journals fills it out faster.",
        "empty_action_url": reverse("accounts:settings_journals"),
        "empty_action_label": "Add journals",
    }


def feed_list(request: HttpRequest) -> HttpResponse:
    # The iPhone app always opens here, so signed out it gets the welcome page.
    # A notification's link carries a query and still returns after signing in.
    if not request.user.is_authenticated and is_native_app(request) and not request.GET:
        return redirect("landing")
    return _feed_list(request)


@login_required
def _feed_list(request: HttpRequest) -> HttpResponse:
    filters = FeedFilters.from_request(request)

    page = services.get_feed_page(request.user, filters=filters)
    papers = page.papers
    states = services.attach_state(request.user, papers)

    profile = request.user.profile
    last_viewed_at = profile.feed_last_viewed_at
    if filters.is_default():
        profile.feed_last_viewed_at = timezone.now()
        profile.save(update_fields=["feed_last_viewed_at"])

    # The divider is a heading for the run of new cards, so it belongs above
    # the first of them exactly once, whichever week it landed in.
    first_new = next(
        (paper.id for paper in papers if last_viewed_at and paper.ingested_at > last_viewed_at),
        None,
    )
    weeks = [_week_context(week, states, first_new=first_new) for week in page.weeks]
    open_weeks = [week for week in weeks if week["cards"]]
    earlier = weeks[len(open_weeks) :]

    context = {
        "open_weeks": open_weeks,
        "earlier_weeks": earlier[:EARLIER_WEEKS],
        "older_weeks": earlier[EARLIER_WEEKS:],
        "total": sum(week["total"] for week in weeks),
        "filters": filters,
        "design_choices": DESIGN_LABELS.items(),
        "active_tab": "feed",
        **_empty_state(filters, profile),
    }
    # Beside the feed on a wide screen. The Featured tab already is this list.
    if filters.tab != "featured":
        context["featured_papers"] = services.featured_this_week(request.user)
    return render(request, "feed/list.html", context)


# Two months of closed weeks in the list; the rest sit behind one more tap.
EARLIER_WEEKS = 8


def _week_context(week: services.WeekGroup, states, *, first_new: int | None = None) -> dict:
    return {
        "week_start": week.week_start,
        "total": week.total,
        "shown": week.shown,
        "next_cursor": week.next_cursor,
        "next_count": min(settings.FEED_WEEK_PAGE_SIZE, week.total - week.shown),
        "cards": [
            {
                "paper": paper,
                "state": states.get(paper.id),
                "show_new_divider": paper.id == first_new,
            }
            for paper in week.papers
        ],
    }


@login_required
def feed_week(request: HttpRequest) -> HttpResponse:
    """One week's papers, for a week the reader opens or asks for more of."""
    if not _is_htmx(request):
        return redirect("feed:list")
    try:
        week_start = date.fromisoformat(request.GET.get("week", ""))
    except ValueError as error:
        raise Http404("Not a week") from error
    filters = FeedFilters.from_request(request)
    week = services.get_week(request.user, week_start, filters=filters)
    states = services.attach_state(request.user, week.papers)
    return render(
        request,
        "feed/_week_papers.html",
        {"week": _week_context(week, states), "is_first_page": not filters.cursor},
    )


@login_required
def feed_count(request: HttpRequest) -> JsonResponse:
    """How many papers a filter would leave, for the button that applies it."""
    filters = FeedFilters.from_request(request)
    return JsonResponse({"count": services.filtered_queryset(request.user, filters).count()})


@login_required
def read_later(request: HttpRequest) -> HttpResponse:
    return _paper_collection(request, collection="saved")


@login_required
def liked(request: HttpRequest) -> HttpResponse:
    return _paper_collection(request, collection="liked")


@login_required
def external_saved(request: HttpRequest) -> HttpResponse:
    return _paper_collection(request, collection="external")


def _paper_collection(request: HttpRequest, *, collection: str) -> HttpResponse:
    cursor = request.GET.get("cursor") or None
    empty_action: dict[str, str] = {}
    if collection == "liked":
        page = services.get_liked_page(request.user, cursor=cursor)
        next_url_name = "feed:liked"
        empty_title = "No liked papers yet"
        empty_body = "Tap the heart on any paper and it will appear here."
    elif collection == "external":
        page = services.get_external_page(request.user, cursor=cursor)
        next_url_name = "feed:external"
        empty_title = "Nothing added from outside yet"
        empty_body = "Papers you share to MedPally, or add with a link, DOI or PMID, are kept here."
        empty_action = {
            "empty_action_url": reverse("feed:add_paper"),
            "empty_action_label": "Add a paper",
        }
    else:
        page = services.get_saved_page(request.user, cursor=cursor)
        next_url_name = "feed:read_later"
        empty_title = "Nothing saved yet"
        empty_body = "Tap the bookmark on any paper to keep it here."

    cards = [{"paper": s.paper, "state": s, "is_new": False} for s in page.states]
    context = {
        "cards": cards,
        "next_cursor": page.next_cursor,
        "next_url_name": next_url_name,
        "active_tab": "saved",
        "collection": collection,
        "from_tab": collection,
        "empty_title": empty_title,
        "empty_body": empty_body,
        "empty_icon": collection,
        "is_first_page": not cursor,
        **empty_action,
    }
    template = "feed/_cards.html" if _is_htmx(request) else "feed/read_later.html"
    return render(request, template, context)


@login_required
def search(request: HttpRequest) -> HttpResponse:
    """Search across the papers this reader is entitled to see.

    Scoped to feed_queryset (subscriptions + specialty + visibility) rather
    than all papers, matching the product's "search your journals" framing —
    not a global PubMed search.
    """
    query = (request.GET.get("q") or "").strip()
    cards: list[dict] = []
    if query:
        # A reader rarely remembers a title as one exact, uninterrupted phrase.
        # Require every fragment, but allow those fragments to appear anywhere
        # in the title (or journal name). Splitting on punctuation means a query
        # such as "SGLT-2, heart failure" still behaves like remembered words.
        terms = re.findall(r"\w+", query)
        title_match = Q()
        journal_match = Q()
        for term in terms:
            title_match &= Q(title__icontains=term)
            journal_match &= Q(journal__display_name__icontains=term)

        search_match = Q(pmid=query)
        if terms:
            search_match |= title_match | journal_match

        matches = list(
            services.feed_queryset(request.user)
            .filter(search_match)
            .order_by("-feed_date", "-id")[:40]
        )
        states = services.attach_state(request.user, matches)
        cards = [{"paper": paper, "state": states.get(paper.id)} for paper in matches]

    recent_searches = services.get_recent_searches(request.user) if not query else []
    return render(
        request,
        "feed/search.html",
        {
            "query": query,
            "cards": cards,
            "recent_searches": recent_searches,
            "active_tab": "search",
        },
    )


# Where a paper was opened from decides which tab stays lit while it is open
# and what its back button is called — the way a pushed screen on iOS keeps
# its tab and names the screen underneath it.
_DETAIL_ORIGINS = {
    "search": ("search", "Search", "feed:search"),
    "recent": ("search", "Search", "feed:search"),
    "saved": ("saved", "Saved", "feed:read_later"),
    "liked": ("saved", "Liked", "feed:liked"),
    "external": ("saved", "External", "feed:external"),
}
_DEFAULT_DETAIL_ORIGIN = ("feed", "Feed", "feed:list")


def paper_detail(request: HttpRequest, pmid: str) -> HttpResponse:
    """Public share page: the generated note and a PubMed link, no login."""
    paper = get_object_or_404(
        Paper.objects.select_related("journal", "summary"), pmid=pmid, is_visible=True
    )
    # A paper still waiting for its note is shown only to whoever shared it in.
    if paper.summary_status != Paper.SummaryStatus.OK and not external.reader_added(
        request.user, paper
    ):
        raise Http404
    context: dict = {"paper": paper, "state": None}
    if request.user.is_authenticated:
        origin = request.GET.get("from")
        now = timezone.now()
        defaults = {"opened_at": now}
        if origin == "search":
            defaults["searched_at"] = now
        context["state"], _ = UserPaperState.objects.update_or_create(
            user=request.user, paper=paper, defaults=defaults
        )
        tab, back_label, back_url_name = _DETAIL_ORIGINS.get(origin, _DEFAULT_DETAIL_ORIGIN)
        context.update(
            active_tab=tab,
            back_label=back_label,
            back_url=reverse(back_url_name),
            bar_title=paper.journal.display_name if paper.journal else paper.journal_name_raw,
        )
    return render(request, "feed/paper_detail.html", context)


def _get_actionable_paper(request: HttpRequest, pmid: str) -> Paper:
    """Only a paper the user could actually have seen can be acted on.

    Without the visibility filter any pmid in the table can be saved or liked
    by posting to the endpoint directly, including papers pulled from the feed
    by an admin. A paper the reader shared in counts as seen by them even
    before its summary exists.
    """
    paper = get_object_or_404(Paper, pmid=pmid, is_visible=True)
    if paper.summary_status != Paper.SummaryStatus.OK and not external.reader_added(
        request.user, paper
    ):
        raise Http404
    return paper


def _get_or_create_state(user, paper: Paper) -> UserPaperState:
    state, _ = UserPaperState.objects.get_or_create(user=user, paper=paper)
    return state


@login_required
@require_POST
def toggle_save(request: HttpRequest, pmid: str) -> HttpResponse:
    paper = _get_actionable_paper(request, pmid)
    state = _get_or_create_state(request.user, paper)
    state.saved_at = None if state.saved_at else timezone.now()
    state.save(update_fields=["saved_at", "updated_at"])
    return render(request, "feed/_save_button.html", {"paper": paper, "state": state})


@login_required
@require_POST
def toggle_like(request: HttpRequest, pmid: str) -> HttpResponse:
    paper = _get_actionable_paper(request, pmid)
    state = _get_or_create_state(request.user, paper)
    state.liked_at = None if state.liked_at else timezone.now()
    state.save(update_fields=["liked_at", "updated_at"])
    return render(request, "feed/_like_button.html", {"paper": paper, "state": state})


@login_required
@require_POST
def dismiss(request: HttpRequest, pmid: str) -> HttpResponse:
    paper = _get_actionable_paper(request, pmid)
    state = _get_or_create_state(request.user, paper)
    state.dismissed_at = timezone.now()
    state.save(update_fields=["dismissed_at", "updated_at"])
    return HttpResponse("")


@login_required
def add_paper(request: HttpRequest) -> HttpResponse:
    """Add a paper from outside the feed: a pasted link, DOI or PMID, or a share.

    Also the installed app's share target. Android hands a shared page over as
    ?title=…&text=…&url=… — the link may arrive in either text or url — so a
    GET only looks the paper up and shows it; saving is a separate POST, so
    a link opened from anywhere can never put something in Saved by itself.
    """
    if request.method == "POST":
        pmid = (request.POST.get("pmid") or "").strip()
        error = ""
        if not pmid.isdigit():
            error = "Choose a paper to save first."
        else:
            try:
                saved = external.save_shared_paper(request.user, pmid)
            except external.PubMedUnavailable:
                error = "We couldn't reach PubMed just now. Try again in a moment."
            except external.PaperNotFound:
                error = "That paper isn't available on PubMed."
            else:
                if saved.already_saved:
                    messages.success(request, "That paper is already in your Saved.")
                elif saved.is_external:
                    messages.success(request, "Saved. It's marked External in your Saved list.")
                else:
                    messages.success(request, "Saved.")
                return redirect("feed:read_later")
        return _render_add_paper(request, query=pmid, error=error)

    shared_url = (request.GET.get("url") or "").strip()
    shared_text = (request.GET.get("text") or "").strip()
    query = (request.GET.get("q") or "").strip()
    title = (request.GET.get("title") or "").strip()
    text = " ".join(part for part in (shared_url, shared_text, query) if part)

    found = None
    error = ""
    if text or title:
        try:
            found = external.find_shared_paper(request.user, text=text, title=title)
        except external.PubMedUnavailable:
            error = "We couldn't reach PubMed just now. Try again in a moment."
        else:
            if found is None:
                error = (
                    "We couldn't match that to a PubMed record. Try the paper's PubMed "
                    "link, its DOI or its PMID."
                )
    return _render_add_paper(
        request, query=shared_url or query or shared_text or title, found=found, error=error
    )


def _render_add_paper(
    request: HttpRequest,
    *,
    query: str,
    found: external.SharedPaper | None = None,
    error: str = "",
) -> HttpResponse:
    return render(
        request,
        "feed/add_paper.html",
        {
            "query": query,
            "found": found,
            "error": error,
            "active_tab": "saved",
            "bar_title": "Add a paper",
        },
    )
