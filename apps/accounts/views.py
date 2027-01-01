"""The three onboarding steps, and the settings pages that reuse them.

Each view takes `is_onboarding` to decide where "next" points — the next
wizard step during onboarding, back to the settings page itself otherwise —
which is the entire cost of getting three settings pages for free.
"""

from __future__ import annotations

from functools import wraps

from allauth.account.internal.flows.email_verification import (
    send_verification_email_to_address,
)
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.catalog.models import Journal, SpecialtyJournal
from apps.common.context_processors import APPEARANCE_CHOICES, APPEARANCE_COOKIE, initials

from . import services
from .forms import FrequencyForm, JournalsForm, ProfileForm
from .models import Profile


def _settings_shell(is_onboarding: bool, title: str) -> dict[str, str]:
    """Keep settings inside the Account tab without changing onboarding."""

    if is_onboarding:
        return {}
    return {"active_tab": "account", "bar_title": title}


def redirect_completed_onboarding(view):
    """A completed profile can never re-enter a wizard URL."""

    @wraps(view)
    def wrapped(request: HttpRequest, *args, **kwargs):
        if kwargs.get("is_onboarding", True) and request.user.profile.has_completed_onboarding:
            names = {
                "profile_step": "accounts:settings_profile",
                "journals_step": "accounts:settings_journals",
                "frequency_step": "accounts:settings_notifications",
            }
            return redirect(names[view.__name__])
        return view(request, *args, **kwargs)

    return wrapped


@login_required
def onboarding_start(request: HttpRequest) -> HttpResponse:
    if request.user.profile.has_completed_onboarding:
        return redirect("feed:list")
    return redirect(services.next_onboarding_url_name(request.user))


@login_required
@redirect_completed_onboarding
def profile_step(request: HttpRequest, is_onboarding: bool = True) -> HttpResponse:
    profile = request.user.profile
    if is_onboarding and not profile.full_name and not profile.specialty_id:
        services.prefill_from_legacy_subscriber(request.user, profile)

    if request.method == "POST":
        # Captured before is_valid(): Django's ModelForm._post_clean() already
        # writes cleaned data onto `instance` (this same `profile` object)
        # during validation, well before save() is called.
        specialty_before = profile.specialty_id
        form = ProfileForm(request.POST, instance=profile)
        if form.is_valid():
            added_journal_count = 0
            with transaction.atomic():
                form.save()
                if profile.specialty_id and profile.specialty_id != specialty_before:
                    if is_onboarding:
                        services.reset_journal_selection_to_specialty_preset(
                            request.user, profile.specialty
                        )
                    else:
                        added_journal_count = services.apply_specialty_preset(
                            request.user, profile.specialty
                        )

            if is_onboarding:
                return redirect("accounts:onboarding_journals")
            if added_journal_count:
                noun = "journal" if added_journal_count == 1 else "journals"
                messages.success(
                    request,
                    f"Profile updated. {added_journal_count} recommended {noun} added.",
                    extra_tags="review-journals",
                )
            else:
                messages.success(request, "Profile updated.")
            return redirect("accounts:account")
    else:
        form = ProfileForm(instance=profile)

    return render(
        request,
        "accounts/profile_form.html",
        {
            "form": form,
            "is_onboarding": is_onboarding,
            "step": 1,
            **_settings_shell(is_onboarding, "Profile"),
        },
    )


def _grouped_journals(specialty) -> list[dict[str, object]]:
    """Your specialty / General medical / Other specialties, in that order."""
    all_journals = list(Journal.objects.filter(is_active=True).order_by("display_name"))

    your_specialty_ids: set[int] = set()
    if specialty is not None:
        your_specialty_ids = set(
            SpecialtyJournal.objects.filter(specialty=specialty, is_default=True).values_list(
                "journal_id", flat=True
            )
        )

    your_specialty = [j for j in all_journals if j.id in your_specialty_ids]
    general = [j for j in all_journals if j.id not in your_specialty_ids and j.is_general]
    other = [j for j in all_journals if j.id not in your_specialty_ids and not j.is_general]
    return [
        {
            "key": "recommended",
            "name": f"Recommended for {specialty.name}" if specialty else "Recommended",
            "description": "Core journals for your specialty",
            "journals": your_specialty,
            "select_all_label": f"{specialty.name} journals" if specialty else "Specialty journals",
            "is_recommended": True,
            "is_open": True,
        },
        {
            "key": "general",
            "name": "General medical",
            "description": "Broad medical journals",
            "journals": general,
            "select_all_label": "",
            "is_recommended": False,
            "is_open": False,
        },
        {
            "key": "other",
            "name": "Other specialties",
            "description": "Browse the full journal catalogue",
            "journals": other,
            "select_all_label": "",
            "is_recommended": False,
            "is_open": False,
        },
    ]


@login_required
@redirect_completed_onboarding
def journals_step(request: HttpRequest, is_onboarding: bool = True) -> HttpResponse:
    profile = request.user.profile
    active_ids = set(
        request.user.journal_subscriptions.filter(is_active=True).values_list(
            "journal_id", flat=True
        )
    )

    if request.method == "POST":
        form = JournalsForm(request.POST)
        if form.is_valid():
            selected_ids = {j.id for j in form.cleaned_data["journals"]}
            services.apply_journal_selection(request.user, selected_ids)

            if is_onboarding:
                return redirect("accounts:onboarding_frequency")
            messages.success(request, "Journals updated.")
            return redirect("accounts:account")
        active_ids = {
            int(journal_id)
            for journal_id in request.POST.getlist("journals")
            if journal_id.isdigit()
        }
    else:
        form = JournalsForm(initial={"journals": active_ids})

    return render(
        request,
        "accounts/journals_form.html",
        {
            "form": form,
            "is_onboarding": is_onboarding,
            "step": 2,
            "groups": _grouped_journals(profile.specialty),
            "active_ids": active_ids,
            "selected_count": len(active_ids),
            **_settings_shell(is_onboarding, "Journals"),
        },
    )


@login_required
@redirect_completed_onboarding
def frequency_step(request: HttpRequest, is_onboarding: bool = True) -> HttpResponse:
    profile = request.user.profile

    if request.method == "POST":
        form = FrequencyForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            if is_onboarding:
                profile.onboarding_completed_at = timezone.now()
                profile.save(update_fields=["onboarding_completed_at"])
                return redirect(reverse("feed:list"))
            messages.success(request, "Preferences updated.")
            return redirect("accounts:account")
    else:
        form = FrequencyForm(instance=profile)

    return render(
        request,
        "accounts/frequency_form.html",
        {
            "form": form,
            "is_onboarding": is_onboarding,
            "step": 3,
            **_settings_shell(is_onboarding, "Notifications"),
        },
    )


#: How each frequency reads at the end of the Account page's sentence.
FREQUENCY_PHRASES = {
    Profile.UpdateFrequency.DAILY: "every day",
    Profile.UpdateFrequency.EVERY_3_DAYS: "every few days",
    Profile.UpdateFrequency.WEEKLY: "every week",
}


def _account_editor(request: HttpRequest, editing: str) -> dict[str, object]:
    """What the editor opened from the Account sentence needs to draw itself.

    The forms post to the settings pages, which own validation and saving, so
    a rejected save lands on the full page with its errors rather than here.
    """
    profile = request.user.profile
    if editing == "journals":
        active_ids = set(
            request.user.journal_subscriptions.filter(
                is_active=True, journal__is_active=True
            ).values_list("journal_id", flat=True)
        )
        return {
            "form": JournalsForm(initial={"journals": active_ids}),
            "groups": _grouped_journals(profile.specialty),
            "active_ids": active_ids,
            "selected_count": len(active_ids),
        }
    if editing == "specialty":
        return {"form": ProfileForm(instance=profile)}
    return {"form": FrequencyForm(instance=profile)}


@login_required
def account(request: HttpRequest) -> HttpResponse:
    """The Account screen: one sentence that says what the reader gets.

    Each highlighted part is a link to ?edit=…, which draws this same page with
    that part's editor open. That keeps it working without JavaScript.
    """
    profile = request.user.profile
    journal_count = Journal.objects.filter(
        is_active=True,
        subscriptions__user=request.user,
        subscriptions__is_active=True,
    ).count()
    email_verified = EmailAddress.objects.filter(
        user=request.user, email=request.user.email, verified=True
    ).exists()
    google = SocialAccount.objects.filter(user=request.user, provider="google").first()
    apple = SocialAccount.objects.filter(user=request.user, provider="apple").exists()

    editing = request.GET.get("edit", "")
    if editing not in {"journals", "specialty", "frequency"}:
        editing = ""
    return render(
        request,
        "accounts/account.html",
        {
            "profile": profile,
            "journal_count": journal_count,
            "frequency_phrase": FREQUENCY_PHRASES[
                Profile.UpdateFrequency(profile.update_frequency)
            ],
            "email_verified": email_verified,
            "google": google,
            "apple": apple,
            "google_email": google.extra_data.get("email", "") if google else "",
            "editing": editing,
            "appearance_choices": APPEARANCE_CHOICES,
            "initials": initials(profile.full_name, request.user.email),
            "bar_title": "Account",
            "active_tab": "account",
            **(_account_editor(request, editing) if editing else {}),
        },
    )


@login_required
@require_POST
def set_appearance(request: HttpRequest) -> HttpResponse:
    """Light, dark, or whatever the device is set to.

    A cookie rather than a profile field, because the choice belongs to the
    device: a dark phone and a light laptop are both right. The server sets it
    because Safari drops cookies set by scripts after a week, and reads it so
    that a page never flashes in the wrong colours first.
    """
    choice = request.POST.get("appearance", "")
    if choice not in dict(APPEARANCE_CHOICES):
        return HttpResponse(status=400)
    # app.js has already changed the colours and only needs the cookie.
    response = (
        HttpResponse(status=204)
        if request.headers.get("X-MedPally-Navigation")
        else redirect("accounts:account")
    )
    if choice == "automatic":
        response.delete_cookie(APPEARANCE_COOKIE, samesite="Lax")
    else:
        response.set_cookie(
            APPEARANCE_COOKIE,
            choice,
            max_age=60 * 60 * 24 * 365,
            samesite="Lax",
            secure=request.is_secure(),
            httponly=True,
        )
    return response


@login_required
@require_POST
def resend_verification(request: HttpRequest) -> HttpResponse:
    """One click from the account screen, rather than allauth's email manager.

    The account screen used to link to allauth's /accounts/email/ page, which
    is a generic address manager — a radio button and three unlabelled-looking
    submit buttons — for a user who has exactly one address and one intention.

    send_verification_email_to_address is what allauth's own EmailView calls
    for `action_send`; going through it keeps the confirmation cooldown and the
    user-facing messaging (see AccountAdapter.add_message) identical to the
    stock flow. It returns False when the cooldown swallowed the request.
    """
    address = EmailAddress.objects.filter(user=request.user, email=request.user.email).first()
    if address is None:
        # A user created before allauth saw them (admin, shell, data import)
        # has no EmailAddress row at all, and so nothing to confirm.
        address = EmailAddress.objects.create(
            user=request.user, email=request.user.email, verified=False, primary=True
        )

    if address.verified:
        messages.info(request, "Your email address is already verified.")
    elif not send_verification_email_to_address(request, address):
        messages.info(
            request,
            "We sent a verification email moments ago — please check your inbox "
            "and spam folder before requesting another.",
        )
    return redirect("accounts:account")


@login_required
def delete_account_confirm(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        confirm_text = (request.POST.get("confirm_text") or "").strip().upper()
        if confirm_text != "DELETE":
            messages.error(request, 'Type "DELETE" to confirm.')
            return render(request, "accounts/delete_account_confirm.html", {})

        user = request.user
        logout(request)
        user.delete()
        messages.success(request, "Your account has been deleted.")
        return redirect("landing")

    return render(request, "accounts/delete_account_confirm.html", {})
