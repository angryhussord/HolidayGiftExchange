from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .matching import NoValidDraw, match_members
from .models import (
    Assignment, AuditEvent, Draw, ExchangeYear, Family, Member, Participation,
    Relationship, Rule,
)


def lock_family(family):
    """All writes serialize on the family row (PostgreSQL in production)."""
    return Family.objects.select_for_update().get(pk=family.pk)


def audit(family, actor, action, details=None, exchange=None):
    return AuditEvent.objects.create(
        family=family, actor=actor, action=action, details=details or {}, exchange=exchange
    )


def require_open(exchange):
    if exchange.closed:
        raise ValidationError("This year is closed. Its assignments and history are frozen.")


def forbidden_pairs(exchange):
    rules = list(Rule.objects.filter(family=exchange.family).select_related("giver", "recipient"))
    relations = list(Relationship.objects.filter(family=exchange.family))
    forbidden = set()
    kinds = {rule.kind for rule in rules}
    for relation in relations:
        pair = (relation.source_id, relation.target_id)
        if relation.kind == Relationship.Kind.PARENT:
            if Rule.Kind.PARENT in kinds:
                forbidden.add(pair)
            if Rule.Kind.CHILD in kinds:
                forbidden.add(pair[::-1])
        elif relation.kind in kinds:
            forbidden.update([pair, pair[::-1]])
    for rule in rules:
        if rule.kind == Rule.Kind.PAIR:
            forbidden.add((rule.giver_id, rule.recipient_id))
    if exchange.avoid_previous_years:
        historical = Assignment.objects.filter(
            draw__exchange__family=exchange.family,
            draw__exchange__year__gte=exchange.year - exchange.avoid_previous_years,
            draw__exchange__year__lt=exchange.year,
            draw__published_at__isnull=False,
        ).values_list("giver_id", "recipient_id")
        forbidden.update(historical)
    return forbidden, rules, relations


def redraw_locked(exchange, actor, reason):
    require_open(exchange)
    previous_draw = exchange.draft or exchange.published
    previous = dict(previous_draw.assignments.values_list(
        "giver_id", "recipient_id"
    )) if previous_draw else {}
    exchange.draft = None
    exchange.published = None
    exchange.save(update_fields=["draft", "published"])
    members = list(Member.objects.filter(
        participation__exchange=exchange,
        participation__participating=True,
    ))
    forbidden, rules, relations = forbidden_pairs(exchange)
    try:
        pairs = match_members([member.pk for member in members], forbidden, previous)
    except NoValidDraw as error:
        audit(exchange.family, actor, "Draw blocked", {
            "reason": reason, "error": str(error),
        }, exchange)
        return str(error)
    draw = Draw.objects.create(
        exchange=exchange, created_by=actor,
        snapshot={
            "members": {str(member.pk): member.name for member in members},
            "rules": [str(rule) for rule in rules],
            "relationships": [
                {"source": relation.source_id, "target": relation.target_id, "kind": relation.kind}
                for relation in relations
            ],
            "avoid_previous_years": exchange.avoid_previous_years,
            "forbidden_pairs": sorted([list(pair) for pair in forbidden]),
        },
    )
    Assignment.objects.bulk_create([
        Assignment(draw=draw, giver_id=giver, recipient_id=recipient)
        for giver, recipient in pairs.items()
    ])
    exchange.draft = draw
    exchange.save(update_fields=["draft"])
    audit(exchange.family, actor, "Draft generated", {
        "draw": draw.pk, "reason": reason,
    }, exchange)
    return None


def redraw_open_years_locked(family, actor, reason):
    errors = []
    for exchange in ExchangeYear.objects.filter(family=family, closed=False):
        error = redraw_locked(exchange, actor, reason)
        if error:
            errors.append(f"{exchange.year}: {error}")
    return errors


@transaction.atomic
def set_participation(family, actor, exchange_id, member_id, participating):
    lock_family(family)
    exchange = ExchangeYear.objects.get(pk=exchange_id, family=family)
    require_open(exchange)
    participation = Participation.objects.get(exchange=exchange, member_id=member_id)
    if participation.participating == participating:
        return None
    before = participation.participating
    participation.participating = participating
    participation.save(update_fields=["participating"])
    audit(family, actor, "Participation changed", {
        "member": participation.member.name, "before": before, "after": participating,
    }, exchange)
    return redraw_locked(exchange, actor, "Participation changed")


@transaction.atomic
def redraw(family, actor, exchange_id):
    lock_family(family)
    exchange = ExchangeYear.objects.get(pk=exchange_id, family=family)
    return redraw_locked(exchange, actor, "Organizer requested redraw")


@transaction.atomic
def publish(family, actor, exchange_id, draw_id):
    lock_family(family)
    exchange = ExchangeYear.objects.get(pk=exchange_id, family=family)
    require_open(exchange)
    if not exchange.draft_id or exchange.draft_id != draw_id:
        raise ValidationError("This draft has changed. Review the current draft before publishing.")
    draw = exchange.draft
    draw.published_at = timezone.now()
    draw.save(update_fields=["published_at"])
    exchange.published = draw
    exchange.draft = None
    exchange.save(update_fields=["published", "draft"])
    audit(family, actor, "Draw published", {"draw": draw.pk}, exchange)
    errors = []
    for future in ExchangeYear.objects.filter(family=family, closed=False, year__gt=exchange.year):
        if future.year - future.avoid_previous_years <= exchange.year:
            error = redraw_locked(future, actor, f"{exchange.year} history changed")
            if error:
                errors.append(f"{future.year}: {error}")
    return errors


@transaction.atomic
def close_year(family, actor, exchange_id):
    lock_family(family)
    exchange = ExchangeYear.objects.get(pk=exchange_id, family=family)
    require_open(exchange)
    if not exchange.published_id or exchange.draft_id:
        raise ValidationError("Publish an approved draw before closing the year.")
    if ExchangeYear.objects.filter(family=family, year__lt=exchange.year, closed=False).exists():
        raise ValidationError("Close earlier years first so repeat history cannot change underneath this year.")
    exchange.closed = True
    exchange.save(update_fields=["closed"])
    audit(family, actor, "Year closed", {"draw": exchange.published_id}, exchange)
