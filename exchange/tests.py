from io import StringIO
import itertools
import random
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import RelationshipForm, RuleForm, WishListForm
from .matching import NoValidDraw, match_members
from .models import (
    Assignment, AuditEvent, Draw, ExchangeYear, Family, Member, Participation,
    Relationship, Rule, WishList,
)
from .services import close_year, forbidden_pairs, publish, redraw, set_participation
from .views import INVITATION_SALT


class MatchingTests(SimpleTestCase):
    def test_matching_reassigns_givers_to_find_a_complete_solution(self):
        members = [1, 2, 3, 4]
        allowed = {(1, 2), (1, 3), (2, 3), (3, 4), (4, 1)}
        forbidden = set(itertools.product(members, members)) - allowed
        result = match_members(members, forbidden, rng=random.Random(7))
        self.assertEqual(result, {1: 2, 2: 3, 3: 4, 4: 1})

    def test_conflicting_rules_never_produce_a_partial_or_relaxed_draw(self):
        with self.assertRaises(NoValidDraw):
            match_members([1, 2, 3], {(1, 2), (1, 3)})
        with self.assertRaises(NoValidDraw):
            match_members([1], set())
        with self.assertRaises(NoValidDraw):
            match_members([], set())

    def test_exhaustive_small_graphs_agree_with_permutation_oracle(self):
        members = [1, 2, 3]
        edges = [(giver, recipient) for giver in members for recipient in members if giver != recipient]
        for bits in itertools.product([False, True], repeat=len(edges)):
            forbidden = {edge for edge, blocked in zip(edges, bits) if blocked}
            solutions = [
                dict(zip(members, recipients))
                for recipients in itertools.permutations(members)
                if all(giver != recipient and (giver, recipient) not in forbidden
                       for giver, recipient in zip(members, recipients))
            ]
            if solutions:
                self.assertIn(match_members(members, forbidden, rng=random.Random(4)), solutions)
            else:
                with self.assertRaises(NoValidDraw):
                    match_members(members, forbidden, rng=random.Random(4))

    def test_random_larger_graphs_agree_with_permutation_oracle(self):
        rng = random.Random(42)
        members = list(range(5))
        for _ in range(80):
            forbidden = {
                (giver, recipient) for giver in members for recipient in members
                if rng.random() < 0.55
            }
            possible = any(
                all(giver != recipient and (giver, recipient) not in forbidden
                    for giver, recipient in zip(members, recipients))
                for recipients in itertools.permutations(members)
            )
            if possible:
                result = match_members(members, forbidden, rng=rng)
                self.assertEqual(set(result), set(members))
                self.assertEqual(set(result.values()), set(members))
                self.assertTrue(all(giver != recipient and (giver, recipient) not in forbidden
                                    for giver, recipient in result.items()))
            else:
                with self.assertRaises(NoValidDraw):
                    match_members(members, forbidden, rng=rng)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class ExchangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.family = Family.objects.create(name="Test family")
        cls.organizer_user = get_user_model().objects.create_user("organizer", password="Festive-secret-123!")
        cls.organizer = Member.objects.create(
            family=cls.family, name="Organizer", user=cls.organizer_user, is_organizer=True
        )
        cls.user = get_user_model().objects.create_user("member", password="Festive-secret-456!")
        cls.member = Member.objects.create(family=cls.family, name="Member", user=cls.user)
        cls.other = Member.objects.create(family=cls.family, name="Other")
        cls.fourth = Member.objects.create(family=cls.family, name="Fourth")
        cls.year = ExchangeYear.objects.create(family=cls.family, year=2026)
        Participation.objects.bulk_create([
            Participation(exchange=cls.year, member=member)
            for member in (cls.organizer, cls.member, cls.other, cls.fourth)
        ])

    def setUp(self):
        self.client.force_login(self.organizer_user)

    def draw_and_publish(self, year=None):
        year = year or self.year
        self.assertIsNone(redraw(self.family, self.organizer_user, year.pk))
        year.refresh_from_db()
        draw = year.draft
        publish(self.family, self.organizer_user, year.pk, draw.pk)
        year.refresh_from_db()
        return draw

    def test_rules_follow_relationship_direction_and_symmetric_pairs(self):
        Relationship.objects.create(
            family=self.family, source=self.organizer, target=self.member, kind="parent"
        )
        Relationship.objects.create(
            family=self.family, source=self.other, target=self.fourth, kind="spouse"
        )
        Rule.objects.create(family=self.family, kind="parent")
        Rule.objects.create(family=self.family, kind="spouse")
        pairs, _, _ = forbidden_pairs(self.year)
        self.assertIn((self.organizer.pk, self.member.pk), pairs)
        self.assertNotIn((self.member.pk, self.organizer.pk), pairs)
        self.assertIn((self.other.pk, self.fourth.pk), pairs)
        self.assertIn((self.fourth.pk, self.other.pk), pairs)
        Rule.objects.create(family=self.family, kind="child")
        Rule.objects.create(
            family=self.family, kind="pair", giver=self.member, recipient=self.other
        )
        pairs, _, _ = forbidden_pairs(self.year)
        self.assertIn((self.member.pk, self.organizer.pk), pairs)
        self.assertIn((self.member.pk, self.other.pk), pairs)

    def test_skip_preserves_history_and_requires_new_approval(self):
        published = self.draw_and_publish()
        before = list(published.assignments.values_list("giver_id", "recipient_id"))
        self.client.force_login(self.user)
        response = self.client.post(reverse("participation", args=[self.year.pk, self.member.pk]), {
            "participating": "no",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.year.refresh_from_db()
        self.assertIsNone(self.year.published)
        self.assertIsNotNone(self.year.draft)
        self.assertEqual(self.year.draft.assignments.count(), 3)
        self.assertFalse(self.year.draft.assignments.filter(giver=self.member).exists())
        self.assertFalse(self.year.draft.assignments.filter(recipient=self.member).exists())
        self.assertEqual(list(published.assignments.values_list("giver_id", "recipient_id")), before)
        self.assertTrue(self.year.events.filter(action="Participation changed").exists())
        self.assertContains(response, "Taking this year off")
        self.assertIsNone(response.context["years"][0].my_assignment)

    def test_failed_redraw_commits_skip_and_logs_failure_without_publishing(self):
        set_participation(self.family, self.organizer_user, self.year.pk, self.other.pk, False)
        set_participation(self.family, self.organizer_user, self.year.pk, self.fourth.pk, False)
        self.draw_and_publish()
        error = set_participation(self.family, self.user, self.year.pk, self.member.pk, False)
        self.assertIn("At least two", error)
        self.year.refresh_from_db()
        self.assertIsNone(self.year.draft)
        self.assertIsNone(self.year.published)
        self.assertFalse(self.year.participation.get(member=self.member).participating)
        self.assertTrue(self.year.events.filter(action="Draw blocked").exists())

    def test_history_excludes_every_published_revision_but_not_unpublished_drafts(self):
        first = self.draw_and_publish()
        published_pairs = set(first.assignments.values_list("giver_id", "recipient_id"))
        redraw(self.family, self.organizer_user, self.year.pk)
        self.year.refresh_from_db()
        unpublished = self.year.draft
        future = ExchangeYear.objects.create(family=self.family, year=2027)
        forbidden, _, _ = forbidden_pairs(future)
        self.assertEqual(forbidden, published_pairs)
        publish(self.family, self.organizer_user, self.year.pk, unpublished.pk)
        forbidden, _, _ = forbidden_pairs(future)
        self.assertEqual(forbidden, published_pairs | set(
            unpublished.assignments.values_list("giver_id", "recipient_id")
        ))
        future.avoid_previous_years = 0
        self.assertEqual(forbidden_pairs(future)[0], set())

    def test_new_year_has_no_previous_published_recipient(self):
        previous = self.draw_and_publish()
        future = ExchangeYear.objects.create(family=self.family, year=2027)
        Participation.objects.bulk_create([
            Participation(exchange=future, member=person.member)
            for person in self.year.participation.all()
        ])
        self.assertIsNone(redraw(self.family, self.organizer_user, future.pk))
        future.refresh_from_db()
        old = set(previous.assignments.values_list("giver_id", "recipient_id"))
        new = set(future.draft.assignments.values_list("giver_id", "recipient_id"))
        self.assertFalse(old & new)

    def test_two_person_repeat_conflict_requires_explicit_lookback_change(self):
        self.year.participation.exclude(member__in=[self.organizer, self.member]).update(participating=False)
        self.draw_and_publish()
        future = ExchangeYear.objects.create(family=self.family, year=2027)
        Participation.objects.bulk_create([
            Participation(exchange=future, member=person)
            for person in (self.organizer, self.member)
        ])
        self.assertIn("No complete draw", redraw(self.family, self.organizer_user, future.pk))
        response = self.client.post(reverse("year_action", args=[future.pk, "lookback"]), {
            "avoid_previous_years": "0",
        })
        self.assertEqual(response.status_code, 302)
        future.refresh_from_db()
        self.assertIsNotNone(future.draft)
        self.assertTrue(future.events.filter(action="Repeat-history window changed").exists())

    def test_publishing_prior_year_invalidates_future_draw_based_on_new_history(self):
        future = ExchangeYear.objects.create(family=self.family, year=2027)
        Participation.objects.bulk_create([
            Participation(exchange=future, member=person.member)
            for person in self.year.participation.all()
        ])
        future_draw = self.draw_and_publish(future)
        earlier = self.draw_and_publish()
        future.refresh_from_db()
        self.assertIsNone(future.published)
        self.assertNotEqual(future.draft_id, future_draw.pk)
        old = set(earlier.assignments.values_list("giver_id", "recipient_id"))
        self.assertFalse(old & set(future.draft.assignments.values_list("giver_id", "recipient_id")))
        publish(self.family, self.organizer_user, future.pk, future.draft_id)
        with self.assertRaisesRegex(ValidationError, "Close earlier years first"):
            close_year(self.family, self.organizer_user, future.pk)

    def test_stale_draft_cannot_be_published(self):
        redraw(self.family, self.organizer_user, self.year.pk)
        self.year.refresh_from_db()
        old_id = self.year.draft_id
        redraw(self.family, self.organizer_user, self.year.pk)
        response = self.client.post(reverse("year_action", args=[self.year.pk, "publish"]), {
            "draw_id": old_id,
        }, follow=True)
        self.assertContains(response, "This draft has changed")
        self.year.refresh_from_db()
        self.assertIsNone(self.year.published)

    def test_closed_year_is_immutable_even_after_family_rule_changes(self):
        published = self.draw_and_publish()
        close_year(self.family, self.organizer_user, self.year.pk)
        with self.assertRaises(ValidationError):
            set_participation(self.family, self.user, self.year.pk, self.member.pk, False)
        response = self.client.post(reverse("rules"), {"type": "rule", "kind": "sibling"})
        self.assertEqual(response.status_code, 302)
        self.year.refresh_from_db()
        self.assertEqual(self.year.published_id, published.pk)
        self.assertEqual(self.year.draws.count(), 1)
        response = self.client.post(reverse("year_action", args=[self.year.pk, "lookback"]), {
            "avoid_previous_years": "0",
        }, follow=True)
        self.assertContains(response, "This year is closed")
        self.year.refresh_from_db()
        self.assertEqual(self.year.avoid_previous_years, 1)

    def test_rule_edit_redraws_open_year_and_logs_reason(self):
        previous = self.draw_and_publish()
        response = self.client.post(reverse("rules"), {
            "type": "rule", "kind": "pair", "giver": self.organizer.pk,
            "recipient": self.member.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.year.refresh_from_db()
        self.assertIsNone(self.year.published)
        self.assertNotEqual(self.year.draft_id, previous.pk)
        self.assertFalse(self.year.draft.assignments.filter(
            giver=self.organizer, recipient=self.member
        ).exists())
        self.assertIn("Added:", self.year.events.first().details["reason"])

    def test_members_see_only_their_recipient_and_cannot_access_organizer_routes(self):
        draw = self.draw_and_publish()
        recipient = draw.assignments.get(giver=self.member).recipient
        WishList.objects.create(member=recipient, label="Recipient list", url="https://example.com/recipient")
        non_recipient = next(
            person for person in (self.organizer, self.other, self.fourth)
            if person.pk != recipient.pk
        )
        WishList.objects.create(member=non_recipient, label="Secret list", url="https://example.com/secret")
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "https://example.com/recipient")
        self.assertNotContains(response, "https://example.com/secret")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        for url in ("family", "rules", "history", "create_year"):
            self.assertEqual(self.client.get(reverse(url)).status_code, 403)
        self.assertEqual(self.client.get(reverse("year", args=[self.year.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("year_action", args=[self.year.pk, "publish"]), {
            "draw_id": draw.pk,
        }).status_code, 403)
        self.assertEqual(self.client.post(
            reverse("participation", args=[self.year.pk, self.organizer.pk]), {"participating": "no"}
        ).status_code, 403)
        redraw(self.family, self.organizer_user, self.year.pk)
        response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, "https://example.com/recipient")
        self.assertIsNone(response.context["years"][0].my_assignment)

    def test_family_scoping_blocks_cross_family_form_inputs_and_routes(self):
        other_family = Family.objects.create(name="Another family")
        stranger = Member.objects.create(family=other_family, name="Stranger")
        stranger_year = ExchangeYear.objects.create(family=other_family, year=2026)
        self.assertEqual(self.client.get(reverse("year", args=[stranger_year.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("invite", args=[stranger.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("history") + f"?year={stranger_year.pk}").status_code, 404)
        form = RelationshipForm({
            "source": self.organizer.pk, "target": stranger.pk, "kind": "parent",
        }, family=self.family)
        self.assertFalse(form.is_valid())
        form = RuleForm({
            "kind": "pair", "giver": self.organizer.pk, "recipient": stranger.pk,
        }, family=self.family)
        self.assertFalse(form.is_valid())

    def test_lists_are_owned_by_member_and_reject_unsafe_schemes(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("lists"), {
            "label": "Amazon", "url": "https://www.amazon.com/hz/wishlist/ls/example",
        })
        self.assertEqual(response.status_code, 302)
        wish_list = WishList.objects.get(member=self.member)
        self.client.force_login(self.organizer_user)
        self.assertEqual(self.client.post(reverse("delete_list", args=[wish_list.pk])).status_code, 404)
        for url in ("javascript:alert(1)", "data:text/html,hello", "ftp://example.com/list"):
            self.assertFalse(WishListForm({"label": "Bad link", "url": url}).is_valid())

    def test_invitation_is_single_use_and_regeneration_invalidates_old_token(self):
        response = self.client.post(reverse("invite", args=[self.other.pk]))
        old_url = response.context["invitation_url"]
        response = self.client.post(reverse("invite", args=[self.other.pk]))
        url = response.context["invitation_url"]
        self.client.logout()
        self.assertEqual(self.client.get(old_url).status_code, 404)
        response = self.client.post(url, {
            "username": "new-family-account",
            "password1": "Bright-snowflakes-709!",
            "password2": "Bright-snowflakes-709!",
        })
        self.assertEqual(response.status_code, 302)
        self.other.refresh_from_db()
        self.assertEqual(self.other.user.username, "new-family-account")
        self.assertFalse(self.other.is_organizer)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertTrue(AuditEvent.objects.filter(action="Invitation accepted").exists())

    def test_expired_invitation_is_rejected(self):
        self.other.refresh_from_db()
        with patch("django.core.signing.time.time", return_value=(timezone.now() - timedelta(days=8)).timestamp()):
            token = signing.dumps({
                "member": self.other.pk, "nonce": str(self.other.invitation_nonce),
            }, salt=INVITATION_SALT)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("join", args=[token])).status_code, 404)

    def test_organizer_command_preserves_last_organizer_and_audits_access(self):
        with self.assertRaisesRegex(CommandError, "last organizer"):
            call_command("set_organizer", "organizer", revoke=True, stdout=StringIO())
        call_command("set_organizer", "member", stdout=StringIO())
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_organizer)
        call_command("set_organizer", "organizer", revoke=True, stdout=StringIO())
        self.organizer.refresh_from_db()
        self.assertFalse(self.organizer.is_organizer)
        self.assertEqual(AuditEvent.objects.filter(
            action="Organizer access changed by operator"
        ).count(), 2)

    def test_invalid_relationships_and_duplicate_relationship_show_form_errors(self):
        response = self.client.post(reverse("rules"), {"type": "relationship", "kind": "parent"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose both people")
        data = {"type": "relationship", "kind": "parent", "source": self.organizer.pk, "target": self.member.pk}
        self.assertEqual(self.client.post(reverse("rules"), data).status_code, 302)
        response = self.client.post(reverse("rules"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")

    def test_member_addition_redraws_only_open_years(self):
        self.draw_and_publish()
        response = self.client.post(reverse("family"), {"name": "New cousin"})
        self.assertEqual(response.status_code, 302)
        member = Member.objects.get(name="New cousin")
        self.year.refresh_from_db()
        self.assertIsNone(self.year.published)
        self.assertTrue(self.year.participation.get(member=member).participating)
        self.assertEqual(self.year.draft.assignments.count(), 5)
        self.assertTrue(self.year.events.filter(action="Participant added").exists())

    def test_create_year_and_all_organizer_pages_render(self):
        response = self.client.post(reverse("create_year"), {"year": 2027, "avoid_previous_years": 1})
        self.assertEqual(response.status_code, 302)
        future = ExchangeYear.objects.get(year=2027)
        self.assertEqual(future.draft.assignments.count(), 4)
        for name in ("dashboard", "family", "rules", "lists", "history", "create_year"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        response = self.client.get(reverse("year", args=[future.pk]))
        self.assertContains(response, "Draw revision history")
        self.assertContains(response, "Approve &amp; publish")
        response = self.client.post(reverse("create_year"), {"year": 2026, "avoid_previous_years": 1})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "chronological order")

    def test_audit_history_pagination_retains_older_events(self):
        AuditEvent.objects.bulk_create([
            AuditEvent(family=self.family, actor=self.organizer_user, action=f"Event {index}")
            for index in range(60)
        ])
        response = self.client.get(reverse("history"))
        self.assertContains(response, "Older")
        self.assertEqual(len(response.context["events"]), 50)
        response = self.client.get(reverse("history") + "?page=2")
        self.assertContains(response, "Event 0")

    def test_csrf_and_http_methods_protect_mutations(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.organizer_user)
        self.assertEqual(csrf_client.post(reverse("family"), {"name": "Forged"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("year_action", args=[self.year.pk, "redraw"])).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)
