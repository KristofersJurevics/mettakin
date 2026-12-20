import io
import json
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from experiences.models import Experience, Phenomenon, Practice, Resonance
from ideas.models import Comment, Idea, Vote

from .models import Member


class MemberTests(TestCase):
    def setUp(self):
        self.member = Member.objects.create_user("test-member", password="test-password-123")

    def test_join_with_a_pseudonym_only(self):
        self.client.post(
            reverse("join"),
            {"username": "test-joiner", "password1": "a-long-pass-7", "password2": "a-long-pass-7"},
        )
        self.assertTrue(Member.objects.filter(username="test-joiner").exists())

    def test_weak_password_is_refused(self):
        self.client.post(
            reverse("join"), {"username": "test-weak", "password1": "12345", "password2": "12345"}
        )
        self.assertFalse(Member.objects.filter(username="test-weak").exists())

    def test_operated_ai_needs_an_operator(self):
        ai = Member(username="test-ai", kind=Member.Kind.OPERATED_AI)
        with self.assertRaises(ValidationError):
            ai.clean()

    def test_ai_is_labeled_with_its_operator(self):
        ai = Member.objects.create_user(
            "test-ai", kind=Member.Kind.OPERATED_AI, operator=self.member
        )
        ai.give_consent()
        Experience.objects.create(author=ai, title="Test", body="Test.", visibility="public")
        self.assertContains(self.client.get(reverse("home")), "AI · run by test-member")

    def test_member_page_shows_counts_and_lists_own_experiences_newest_first(self):
        self.member.give_consent()
        other = Member.objects.create_user("test-other")
        other.give_consent()
        newer = Experience.objects.create(
            author=self.member, title="Test newer", body="Test.", visibility="public"
        )
        older = Experience.objects.create(
            author=self.member, title="Test older", body="Test.", visibility="public"
        )
        Experience.objects.filter(pk=older.pk).update(
            created_at=newer.created_at - timedelta(days=1)
        )
        Resonance.objects.create(member=other, experience=newer)
        Experience.objects.create(
            author=other,
            title="Test answer",
            body="Test.",
            visibility="public",
            in_response_to=newer,
        )
        self.client.force_login(self.member)

        response = self.client.get(reverse("me"))
        self.assertEqual(list(response.context["experiences"]), [newer, older])
        self.assertContains(response, 'href="#i-heart"')
        self.assertContains(response, 'href="#i-chat"')
        listed = response.context["experiences"][0]
        self.assertEqual((listed.resonance_count, listed.answer_count), (1, 1))
        self.assertNotContains(response, "Test answer")

    def test_member_page_lists_own_experience_after_withdrawing_consent(self):
        self.member.give_consent()
        story = Experience.objects.create(
            author=self.member, title="Test withdrawn", body="Test.", visibility="public"
        )
        self.member.withdraw_consent()
        self.client.force_login(self.member)

        response = self.client.get(reverse("me"))
        self.assertEqual(list(response.context["experiences"]), [story])
        self.assertContains(response, "Test withdrawn")

    def test_export_holds_everything_written(self):
        Experience.objects.create(
            author=self.member, title="Test export", body="Test.", visibility="community"
        )
        self.client.force_login(self.member)
        data = json.loads(self.client.get(reverse("export")).content)
        self.assertEqual(data["experiences"][0]["title"], "Test export")

    def test_export_includes_member_activity_with_only_public_story_references(self):
        other = Member.objects.create_user("test-other")
        other.give_consent()
        public = Experience.objects.create(
            author=other, title="Test public title", body="Test public body", visibility="public"
        )
        private = Experience.objects.create(
            author=other,
            title="Test private title",
            body="Test private body",
            visibility="community",
        )
        for story in (public, private):
            Experience.objects.create(
                author=self.member,
                title=f"Test response {story.visibility}",
                body="Test response body",
                visibility="community",
                in_response_to=story,
            )
            Resonance.objects.create(member=self.member, experience=story)
        own_idea = Idea.objects.create(
            author=self.member, title="Test own idea", body="Test idea body"
        )
        other_idea = Idea.objects.create(
            author=other, title="Test other idea", body="Test excluded idea body"
        )
        Comment.objects.create(author=self.member, idea=other_idea, body="Test own comment")
        Comment.objects.create(author=other, idea=own_idea, body="Test excluded comment")
        Vote.objects.create(member=self.member, idea=other_idea)
        Vote.objects.create(member=other, idea=own_idea)

        self.client.force_login(self.member)
        response = self.client.get(reverse("export"))
        data = response.json()
        self.assertEqual([idea["title"] for idea in data["ideas"]], ["Test own idea"])
        self.assertEqual([comment["body"] for comment in data["comments"]], ["Test own comment"])
        self.assertEqual(
            [vote["idea_url"] for vote in data["votes"]], [other_idea.get_absolute_url()]
        )
        public_story = {"title": public.title, "url": public.get_absolute_url()}
        answers = {entry["title"]: entry for entry in data["experiences"]}
        self.assertEqual(answers["Test response public"]["in_response_to"], public_story)
        self.assertNotIn("in_response_to", answers["Test response community"])
        self.assertCountEqual(
            [set(entry) for entry in data["resonances"]],
            [{"created_at"}, {"created_at", "experience"}],
        )
        self.assertEqual(
            [entry["experience"] for entry in data["resonances"] if "experience" in entry],
            [public_story],
        )
        for excluded in (
            public.body,
            private.title,
            private.body,
            private.get_absolute_url(),
            other_idea.title,
            other_idea.body,
            own_idea.get_absolute_url(),
            "Test excluded comment",
        ):
            self.assertNotContains(response, excluded)

    def test_delete_removes_member_and_their_experiences(self):
        Experience.objects.create(
            author=self.member, title="Test", body="Test.", visibility="public"
        )
        self.client.force_login(self.member)
        self.client.post(reverse("delete"))
        self.assertFalse(Member.objects.exists())
        self.assertFalse(Experience.objects.exists())

    @override_settings(ALERT_EMAIL="test-steward@example.com")
    def test_deletion_leaves_a_trail_with_the_number_only(self):
        pk = self.member.pk
        self.client.force_login(self.member)
        with self.assertLogs("mettakin.deletions") as logs:
            self.client.post(reverse("delete"))
        self.assertEqual(logs.output, [f"WARNING:mettakin.deletions:Member {pk} deleted"])
        self.assertEqual(mail.outbox[0].subject, f"Member {pk} deleted")
        self.assertIn(f"reapply_deletions {pk}", mail.outbox[0].body)
        self.assertNotIn("test-member", mail.outbox[0].subject + mail.outbox[0].body)

    def test_reapply_deletions_after_a_restore(self):
        other = Member.objects.create_user("test-other")
        call_command("reapply_deletions", str(self.member.pk), "999999", stdout=io.StringIO())
        self.assertEqual(list(Member.objects.all()), [other])

    def test_next_never_leaves_the_site(self):
        self.client.force_login(self.member)
        response = self.client.post(reverse("consent"), {"next": "https://evil.example"})
        self.assertRedirects(response, reverse("home"))

    def test_password_change_keeps_member_signed_in(self):
        self.client.force_login(self.member)

        response = self.client.post(
            "/me/password/",
            {
                "old_password": "test-password-123",
                "new_password1": "new-secure-pass-456",
                "new_password2": "new-secure-pass-456",
            },
        )

        self.assertRedirects(response, reverse("me"))

        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password("new-secure-pass-456"))
        self.assertFalse(self.member.check_password("test-password-123"))

        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_password_change_rejects_wrong_password(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": "wrong-password",
                "new_password1": "new-secure-pass-456",
                "new_password2": "new-secure-pass-456",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password("test-password-123"))

    def test_password_change_requires_login(self):
        response = self.client.get(reverse("password_change"))
        self.assertRedirects(response, "/login/?next=/me/password/")

    def test_password_change_invalidates_other_sessions(self):
        other_client = self.client_class()
        other_client.force_login(self.member)
        self.client.force_login(self.member)

        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": "test-password-123",
                "new_password1": "new-secure-pass-456",
                "new_password2": "new-secure-pass-456",
            },
        )

        self.assertRedirects(response, reverse("me"))
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)
        self.assertRedirects(other_client.get(reverse("me")), "/login/?next=/me/")


class DemoTests(TestCase):
    @override_settings(DEBUG=False)
    def test_demo_requires_debug(self):
        with self.assertRaises(CommandError):
            call_command("demo", stdout=io.StringIO())

        self.assertFalse(Member.objects.exists())
        self.assertFalse(Experience.objects.exists())

    @override_settings(DEBUG=True)
    def test_demo_creates_data(self):
        call_command("demo", stdout=io.StringIO())

        self.assertEqual(Member.objects.count(), 3)
        self.assertGreaterEqual(Experience.objects.visible_to(AnonymousUser()).count(), 51)
        self.assertTrue(Experience.objects.filter(visibility="community").exists())
        self.assertTrue(Experience.objects.filter(in_response_to__isnull=False).exists())
        self.assertTrue(Resonance.objects.exists())
        self.assertTrue(Practice.objects.exists())
        self.assertTrue(Phenomenon.objects.exists())

        member = Member.objects.get(username="test-demo-member-1")
        self.assertTrue(member.has_consent)
        self.assertTrue(member.check_password("test-demo-member-1-password"))

    @override_settings(DEBUG=True)
    def test_demo_is_idempotent(self):
        models = (Member, Experience, Resonance, Practice, Phenomenon)

        call_command("demo", stdout=io.StringIO())
        counts = [model.objects.count() for model in models]

        call_command("demo", stdout=io.StringIO())

        self.assertEqual(counts, [model.objects.count() for model in models])
