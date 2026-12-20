from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import AnonymousUser
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from experiences.models import Experience

from .forms import JoinForm


def safe_next(request, fallback="home"):
    next_url = request.POST.get("next") or request.GET.get("next")
    if next_url and url_has_allowed_host_and_scheme(next_url, {request.get_host()}):
        return next_url
    return fallback


def join(request):
    form = JoinForm(request.POST or None)
    if form.is_valid():
        login(request, form.save())
        return redirect(safe_next(request))
    return render(request, "members/join.html", {"form": form})


@login_required
def consent(request):
    if request.method == "POST":
        request.user.give_consent()
        return redirect(safe_next(request))
    return render(request, "members/consent.html", {"next": safe_next(request, "")})


@login_required
def me(request):
    member = request.user
    if member.has_consent:
        experiences = Experience.objects.listed(member).filter(author=member)
    else:
        experiences = member.experiences.order_by("-created_at", "-pk")
    return render(request, "members/me.html", {"experiences": experiences})


@login_required
def export(request):
    member = request.user
    experiences = list(member.experiences.prefetch_related("phenomena").select_related("practice"))
    resonances = list(member.resonances.all())
    referenced_ids = {e.in_response_to_id for e in experiences if e.in_response_to_id is not None}
    referenced_ids.update(r.experience_id for r in resonances)
    public_stories = {
        story.pk: {"title": story.title, "url": story.get_absolute_url()}
        for story in Experience.objects.visible_to(AnonymousUser()).filter(pk__in=referenced_ids)
    }
    data = {
        "name": member.username,
        "joined": member.date_joined,
        "consent_given_at": member.consent_given_at,
        "experiences": [
            {
                "title": e.title,
                "body": e.body,
                "practice": str(e.practice or ""),
                "phenomena": [str(p) for p in e.phenomena.all()],
                "visibility": e.visibility,
                "created_at": e.created_at,
                **(
                    {"in_response_to": public_stories[e.in_response_to_id]}
                    if e.in_response_to_id in public_stories
                    else {}
                ),
            }
            for e in experiences
        ],
        "ideas": [
            {"title": idea.title, "body": idea.body, "created_at": idea.created_at}
            for idea in member.ideas.order_by("-created_at", "-pk")
        ],
        "comments": [
            {
                "body": comment.body,
                "idea_url": comment.idea.get_absolute_url(),
                "created_at": comment.created_at,
            }
            for comment in member.idea_comments.select_related("idea")
        ],
        "resonances": [
            {
                "created_at": resonance.created_at,
                **(
                    {"experience": public_stories[resonance.experience_id]}
                    if resonance.experience_id in public_stories
                    else {}
                ),
            }
            for resonance in resonances
        ],
        "votes": [
            {"idea_url": vote.idea.get_absolute_url(), "created_at": vote.created_at}
            for vote in member.votes.select_related("idea").order_by("-created_at", "-pk")
        ],
    }
    response = JsonResponse(data, json_dumps_params={"indent": 2})
    response["Content-Disposition"] = 'attachment; filename="mettakin.json"'
    return response


@login_required
@require_POST
def withdraw_consent(request):
    request.user.withdraw_consent()
    return redirect("me")


@login_required
@require_POST
def delete(request):
    member = request.user
    logout(request)
    member.delete()
    return redirect("home")
