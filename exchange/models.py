import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, URLValidator
from django.db import models
from django.db.models import F, Q


class Family(models.Model):
    name = models.CharField(max_length=100, default="Our family")

    def __str__(self):
        return self.name


class Member(models.Model):
    family = models.ForeignKey(Family, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT
    )
    is_organizer = models.BooleanField(default=False)
    invitation_nonce = models.UUIDField(default=uuid.uuid4)

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self):
        return self.name


class WishList(models.Model):
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="wish_lists")
    label = models.CharField(max_length=100)
    url = models.URLField(
        max_length=2000, validators=[URLValidator(schemes=["https", "http"])]
    )

    def __str__(self):
        return self.label


class Relationship(models.Model):
    class Kind(models.TextChoices):
        PARENT = "parent", "Parent of"
        SPOUSE = "spouse", "Spouse / partner of"
        SIBLING = "sibling", "Sibling of"

    family = models.ForeignKey(Family, on_delete=models.PROTECT)
    source = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="+")
    target = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=20, choices=Kind.choices)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(source=F("target")), name="relationship_not_self"),
            models.UniqueConstraint(
                fields=["family", "source", "target", "kind"], name="unique_relationship"
            ),
        ]

    def clean(self):
        if not self.source_id or not self.target_id:
            raise ValidationError("Choose both people for this relationship.")
        if self.source_id == self.target_id:
            raise ValidationError("A person cannot be related to themselves.")
        if self.source.family_id != self.family_id or self.target.family_id != self.family_id:
            raise ValidationError("Both people must belong to this family.")


class Rule(models.Model):
    class Kind(models.TextChoices):
        PARENT = "parent", "Parents do not buy for their children"
        CHILD = "child", "Children do not buy for their parents"
        SPOUSE = "spouse", "Spouses / partners do not buy for each other"
        SIBLING = "sibling", "Siblings do not buy for each other"
        PAIR = "pair", "Exclude a specific giver and recipient"

    family = models.ForeignKey(Family, on_delete=models.PROTECT)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    giver = models.ForeignKey(
        Member, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recipient = models.ForeignKey(
        Member, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    def clean(self):
        if self.kind == self.Kind.PAIR:
            if not self.giver_id or not self.recipient_id:
                raise ValidationError("Choose both a giver and recipient for a pair exclusion.")
            if self.giver_id == self.recipient_id:
                raise ValidationError("Self-gifting is already excluded.")
            if self.giver.family_id != self.family_id or self.recipient.family_id != self.family_id:
                raise ValidationError("Both people must belong to this family.")
        elif self.giver_id or self.recipient_id:
            raise ValidationError("Only a specific-pair rule accepts a giver and recipient.")

    def __str__(self):
        if self.kind == self.Kind.PAIR:
            return f"{self.giver} does not buy for {self.recipient}"
        return self.get_kind_display()


class ExchangeYear(models.Model):
    family = models.ForeignKey(Family, on_delete=models.PROTECT)
    year = models.PositiveIntegerField(
        validators=[MinValueValidator(2000), MaxValueValidator(9999)]
    )
    avoid_previous_years = models.PositiveSmallIntegerField(
        default=1, validators=[MaxValueValidator(100)]
    )
    closed = models.BooleanField(default=False)
    draft = models.ForeignKey(
        "Draw", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    published = models.ForeignKey(
        "Draw", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-year"]
        constraints = [
            models.UniqueConstraint(fields=["family", "year"], name="unique_family_year")
        ]

    def __str__(self):
        return str(self.year)


class Participation(models.Model):
    exchange = models.ForeignKey(
        ExchangeYear, on_delete=models.PROTECT, related_name="participation"
    )
    member = models.ForeignKey(Member, on_delete=models.PROTECT)
    participating = models.BooleanField(default=True)

    class Meta:
        ordering = ["member__name"]
        constraints = [
            models.UniqueConstraint(fields=["exchange", "member"], name="unique_participation")
        ]


class Draw(models.Model):
    exchange = models.ForeignKey(ExchangeYear, on_delete=models.PROTECT, related_name="draws")
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    # Names, rules and lookback are snapshots; later edits do not rewrite history.
    snapshot = models.JSONField(default=dict)

    class Meta:
        ordering = ["-pk"]


class Assignment(models.Model):
    draw = models.ForeignKey(Draw, on_delete=models.PROTECT, related_name="assignments")
    giver = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="+")
    recipient = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["draw", "giver"], name="one_recipient_per_giver"),
            models.UniqueConstraint(fields=["draw", "recipient"], name="one_giver_per_recipient"),
            models.CheckConstraint(condition=~Q(giver=F("recipient")), name="assignment_not_self"),
        ]


class AuditEvent(models.Model):
    family = models.ForeignKey(Family, on_delete=models.PROTECT)
    exchange = models.ForeignKey(
        ExchangeYear, null=True, blank=True, on_delete=models.PROTECT, related_name="events"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    action = models.CharField(max_length=100)
    details = models.JSONField(default=dict)

    class Meta:
        ordering = ["-pk"]
