import uuid
from functools import wraps

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .forms import (
    JoinForm, LookbackForm, MemberForm, RelationshipForm, RuleForm, WishListForm, YearForm,
)
from .models import (
    Assignment, AuditEvent, ExchangeYear, Member, Participation, Relationship, Rule, WishList,
)
from .services import (
    audit, close_year, lock_family, publish, redraw, redraw_locked, redraw_open_years_locked,
    require_open, set_participation,
)

INVITATION_SALT = "holiday-family-invitation"


def family_required(view=None, *, organizer=False):
    def decorate(function):
        @login_required
        @wraps(function)
        def wrapped(request, *args, **kwargs):
            request.member = get_object_or_404(
                Member.objects.select_related("family"), user=request.user
            )
            if organizer and not request.member.is_organizer:
                raise PermissionDenied
            return function(request, *args, **kwargs)
        return wrapped
    return decorate(view) if view else decorate


def report_errors(request, errors):
    for error in errors:
        messages.error(request, error)


@family_required
def dashboard(request):
    years = list(ExchangeYear.objects.filter(
        family=request.member.family
    ).select_related("draft", "published"))
    for year in years:
        year.my_participation = year.participation.filter(member=request.member).first()
        year.my_assignment = None
        if year.published_id and year.my_participation and year.my_participation.participating:
            year.my_assignment = Assignment.objects.filter(
                draw=year.published, giver=request.member
            ).select_related("recipient").prefetch_related("recipient__wish_lists").first()
    return render(request, "exchange/dashboard.html", {"years": years})


@family_required
def lists(request):
    form = WishListForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            lock_family(request.member.family)
            wish_list = form.save(commit=False)
            wish_list.member = request.member
            wish_list.save()
            audit(request.member.family, request.user, "Wish list added", {
                "member": request.member.name, "label": wish_list.label,
            })
        messages.success(request, "Wish list saved.")
        return redirect("lists")
    return render(request, "exchange/lists.html", {
        "form": form, "wish_lists": request.member.wish_lists.all(),
    })


@require_POST
@family_required
def delete_list(request, pk):
    with transaction.atomic():
        lock_family(request.member.family)
        wish_list = get_object_or_404(WishList, pk=pk, member=request.member)
        audit(request.member.family, request.user, "Wish list removed", {
            "member": request.member.name, "label": wish_list.label,
        })
        wish_list.delete()
    messages.success(request, "Wish list removed.")
    return redirect("lists")


@family_required(organizer=True)
def family(request):
    form = MemberForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            lock_family(request.member.family)
            member = form.save(commit=False)
            member.family = request.member.family
            member.save()
            audit(member.family, request.user, "Member added", {"member": member.name})
            for year in ExchangeYear.objects.filter(family=member.family, closed=False):
                Participation.objects.create(exchange=year, member=member)
                audit(member.family, request.user, "Participant added", {"member": member.name}, year)
            errors = redraw_open_years_locked(member.family, request.user, "Family member added")
        messages.success(request, "Member added. Generate an invitation for their account.")
        report_errors(request, errors)
        return redirect("family")
    return render(request, "exchange/family.html", {
        "form": form, "members": Member.objects.filter(
            family=request.member.family
        ).prefetch_related("wish_lists"),
    })


@require_POST
@family_required(organizer=True)
def invite(request, pk):
    with transaction.atomic():
        lock_family(request.member.family)
        member = get_object_or_404(Member, pk=pk, family=request.member.family)
        if member.user_id:
            messages.error(request, "This member already has an account.")
            return redirect("family")
        member.invitation_nonce = uuid.uuid4()
        member.save(update_fields=["invitation_nonce"])
        token = signing.dumps({
            "member": member.pk, "nonce": str(member.invitation_nonce),
        }, salt=INVITATION_SALT)
        audit(member.family, request.user, "Invitation generated", {"member": member.name})
    url = request.build_absolute_uri(reverse("join", args=[token]))
    return render(request, "exchange/invitation.html", {"invitation_url": url, "invited_member": member})


def invitation_member(token):
    try:
        payload = signing.loads(token, salt=INVITATION_SALT, max_age=7 * 24 * 60 * 60)
    except signing.BadSignature as error:
        raise Http404("This invitation is invalid or expired.") from error
    return get_object_or_404(
        Member, pk=payload["member"], invitation_nonce=payload["nonce"], user__isnull=True
    )


def join(request, token):
    member = invitation_member(token)
    if request.user.is_authenticated:
        messages.error(request, "Sign out before accepting an invitation for a new account.")
        return redirect("dashboard")
    form = JoinForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        with transaction.atomic():
            lock_family(member.family)
            member = invitation_member(token)
            if form.is_valid():
                user = form.save()
                member.user = user
                member.invitation_nonce = uuid.uuid4()
                member.save(update_fields=["user", "invitation_nonce"])
                audit(member.family, user, "Invitation accepted", {"member": member.name})
                login(request, user)
                return redirect("dashboard")
    return render(request, "exchange/join.html", {"form": form, "invited_member": member})


@family_required(organizer=True)
def rules(request):
    relation_form = RelationshipForm(
        request.POST if request.method == "POST" and request.POST.get("type") == "relationship" else None,
        family=request.member.family,
    )
    rule_form = RuleForm(
        request.POST if request.method == "POST" and request.POST.get("type") == "rule" else None,
        family=request.member.family,
    )
    if request.method == "POST":
        if request.POST.get("type") not in ("relationship", "rule"):
            messages.error(request, "Choose whether to add a relationship or a rule.")
            return redirect("rules")
        with transaction.atomic():
            lock_family(request.member.family)
            form = relation_form if request.POST.get("type") == "relationship" else rule_form
            if form.is_valid():
                item = form.save(commit=False)
                try:
                    item.full_clean()
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    item.save()
                    detail = (
                        f"{item.source} {item.get_kind_display()} {item.target}"
                        if isinstance(item, Relationship) else str(item)
                    )
                    audit(request.member.family, request.user, "Relationship or rule added", {"value": detail})
                    errors = redraw_open_years_locked(
                        request.member.family, request.user, f"Added: {detail}"
                    )
                    messages.success(request, "Saved. Open-year draws require fresh approval.")
                    report_errors(request, errors)
                    return redirect("rules")
    return render(request, "exchange/rules.html", {
        "relation_form": relation_form, "rule_form": rule_form,
        "relationships": Relationship.objects.filter(family=request.member.family).select_related("source", "target"),
        "rules": Rule.objects.filter(family=request.member.family).select_related("giver", "recipient"),
    })


@require_POST
@family_required(organizer=True)
def delete_rule(request, kind, pk):
    with transaction.atomic():
        lock_family(request.member.family)
        if kind not in ("relationship", "rule"):
            raise Http404
        model = Relationship if kind == "relationship" else Rule
        item = get_object_or_404(model, pk=pk, family=request.member.family)
        detail = (
            f"{item.source} {item.get_kind_display()} {item.target}"
            if isinstance(item, Relationship) else str(item)
        )
        item.delete()
        audit(request.member.family, request.user, "Relationship or rule removed", {"value": detail})
        errors = redraw_open_years_locked(
            request.member.family, request.user, f"Removed: {detail}"
        )
    messages.success(request, "Removed. Open-year draws require fresh approval.")
    report_errors(request, errors)
    return redirect("rules")


@family_required(organizer=True)
def create_year(request):
    form = YearForm(request.POST if request.method == "POST" else None, family=request.member.family)
    if request.method == "POST":
        with transaction.atomic():
            lock_family(request.member.family)
            if form.is_valid():
                latest = ExchangeYear.objects.filter(family=request.member.family).first()
                if latest and form.cleaned_data["year"] <= latest.year:
                    form.add_error("year", "Create years in chronological order, after the latest existing year.")
                else:
                    year = form.save()
                    Participation.objects.bulk_create([
                        Participation(exchange=year, member=member)
                        for member in Member.objects.filter(family=request.member.family)
                    ])
                    audit(request.member.family, request.user, "Year created", {
                        "year": year.year, "avoid_previous_years": year.avoid_previous_years,
                    }, year)
                    error = redraw_locked(year, request.user, "Year created")
                    if error:
                        messages.error(request, error)
                    else:
                        messages.success(request, "Year created with a draft ready for review.")
                    return redirect("year", pk=year.pk)
    return render(request, "exchange/form.html", {"form": form, "title": "Start a new exchange"})


@family_required(organizer=True)
def year_detail(request, pk):
    year = get_object_or_404(ExchangeYear, pk=pk, family=request.member.family)
    draws = list(year.draws.prefetch_related("assignments"))
    for draw in draws:
        names = draw.snapshot["members"]
        draw.rows = [
            {"giver": names[str(assignment.giver_id)], "recipient": names[str(assignment.recipient_id)]}
            for assignment in draw.assignments.all()
        ]
    return render(request, "exchange/year.html", {
        "year": year,
        "participation": year.participation.select_related("member"),
        "draw": year.draft or year.published,
        "lookback_form": LookbackForm(instance=year),
        "events": year.events.select_related("actor")[:100],
        "draws": draws,
    })


@require_POST
@family_required
def participation(request, pk, member_pk):
    year = get_object_or_404(ExchangeYear, pk=pk, family=request.member.family)
    get_object_or_404(Participation, exchange=year, member_id=member_pk)
    if member_pk != request.member.pk and not request.member.is_organizer:
        raise PermissionDenied
    value = request.POST.get("participating")
    if value not in ("yes", "no"):
        messages.error(request, "Choose whether to participate or skip.")
    else:
        try:
            error = set_participation(
                request.member.family, request.user, pk, member_pk, value == "yes"
            )
        except ValidationError as error:
            messages.error(request, "; ".join(error.messages))
        else:
            messages.success(request, "Participation saved. Any changed draw needs organizer approval.")
            if error:
                messages.error(request, error)
    return redirect("year", pk=pk) if request.member.is_organizer else redirect("dashboard")


@require_POST
@family_required(organizer=True)
def year_action(request, pk, action):
    get_object_or_404(ExchangeYear, pk=pk, family=request.member.family)
    try:
        if action == "redraw":
            error = redraw(request.member.family, request.user, pk)
            if error:
                messages.error(request, error)
            else:
                messages.success(request, "New draft ready for review; members cannot see it yet.")
        elif action == "publish":
            try:
                draw_id = int(request.POST.get("draw_id", ""))
            except ValueError:
                raise ValidationError("Review a valid draft before publishing.")
            errors = publish(request.member.family, request.user, pk, draw_id)
            messages.success(request, "Approved draw published to each member privately.")
            report_errors(request, errors)
        elif action == "close":
            close_year(request.member.family, request.user, pk)
            messages.success(request, "Year closed. Its final assignments are frozen.")
        elif action == "lookback":
            with transaction.atomic():
                lock_family(request.member.family)
                year = ExchangeYear.objects.get(pk=pk, family=request.member.family)
                require_open(year)
                before = year.avoid_previous_years
                form = LookbackForm(request.POST, instance=year)
                if not form.is_valid():
                    raise ValidationError("Repeat-history window must be a whole number between 0 and 100.")
                form.save()
                audit(request.member.family, request.user, "Repeat-history window changed", {
                    "before": before, "after": year.avoid_previous_years,
                }, year)
                error = redraw_locked(year, request.user, "Repeat-history window changed")
                if error:
                    messages.error(request, error)
                else:
                    messages.success(request, "Repeat-history window updated; review the new draft.")
        else:
            raise Http404
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
    return redirect("year", pk=pk)


@family_required(organizer=True)
def history(request):
    events = AuditEvent.objects.filter(family=request.member.family).select_related("actor", "exchange")
    selected_year = request.GET.get("year")
    if selected_year:
        if not selected_year.isdecimal():
            raise Http404
        get_object_or_404(ExchangeYear, pk=selected_year, family=request.member.family)
        events = events.filter(exchange_id=selected_year)
    return render(request, "exchange/history.html", {
        "events": Paginator(events, 50).get_page(request.GET.get("page")),
        "selected_year": selected_year,
    })
