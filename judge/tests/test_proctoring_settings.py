from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, ContestParticipation, ProctorDraft, ProctorEvent, ProctorEventKind, ProctorFeature, \
    ProctorOps, ProctorOverride, ProctorSession, effective_features
from judge.models.tests.util import create_contest, create_contest_participation, create_problem, create_user


class ProctoringSettingsTest(TestCase):
    fields = ('proctor_enabled', 'proctor_lock_clipboard', 'proctor_block_shortcuts', 'proctor_fullscreen',
              'proctor_idle_check', 'proctor_extension_check', 'proctor_protect_statement')
    defaults = (False, True, True, True, True, True, False)
    flipped = (True, False, False, False, False, False, True)

    @classmethod
    def setUpTestData(cls):
        cls.author = create_user('author', user_permissions=['edit_own_contest', 'clone_contest'])
        cls.student = create_user('student').profile
        cls.contest = create_contest('exam', authors=['author'], is_visible=True)

    def settings_for(self, contest):
        return tuple(getattr(contest, field) for field in self.fields)

    def override(self, feature, enabled):
        return self.contest.proctor_overrides.create(user=self.student, feature=feature, enabled=enabled)

    def test_defaults(self):
        self.assertEqual(self.settings_for(self.contest), self.defaults)

    def test_edit_permissions(self):
        contest = self.contest
        url = reverse('contest_edit', args=[contest.key])
        start = timezone.localtime() + timezone.timedelta(days=1)
        data = {
            'key': contest.key, 'name': contest.name, 'description': 'Exam',
            'start_time': start.strftime('%Y-%m-%d %H:%M:%S'),
            'end_time': (start + timezone.timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S'),
            'scoreboard_visibility': contest.scoreboard_visibility, 'format_name': contest.format_name,
            'frozen_last_minutes': 0, 'is_visible': 'on',
            'contest_problems-TOTAL_FORMS': 0, 'contest_problems-INITIAL_FORMS': 0,
        }
        self.client.force_login(self.author)
        for values in (self.flipped, self.defaults):
            checked = {key: 'on' for key, value in zip(self.fields, values) if value}
            response = self.client.post(url, {**data, **checked})
            self.assertEqual(response.status_code, 302)
            contest.refresh_from_db()
            self.assertEqual(self.settings_for(contest), values)

        self.client.force_login(self.student.user)
        self.client.post(url, {**data, 'proctor_enabled': 'on'})
        contest.refresh_from_db()
        self.assertEqual(self.settings_for(contest), self.defaults)

    def test_clone(self):
        Contest.objects.filter(pk=self.contest.pk).update(**dict(zip(self.fields, self.flipped)))
        self.override(ProctorFeature.FULLSCREEN, True)
        self.client.force_login(self.author)
        response = self.client.post(reverse('contest_clone', args=[self.contest.key]), {'key': 'copy'})
        self.assertRedirects(response, reverse('contest_edit', args=['copy']), fetch_redirect_response=False)
        clone = Contest.objects.get(key='copy')
        self.assertEqual(self.settings_for(clone), self.flipped)
        self.assertFalse(clone.proctor_overrides.exists())
        self.assertTrue(self.contest.proctor_overrides.exists())

    def test_feature_overrides(self):
        self.contest.proctor_enabled = True
        self.contest.proctor_fullscreen = False
        expected = dict.fromkeys(ProctorFeature.values, True)
        expected['fullscreen'] = expected['protect_statement'] = False
        self.assertEqual(effective_features(self.contest, self.student), expected)
        override = self.override(ProctorFeature.FULLSCREEN, True)
        self.override(ProctorFeature.IDLE_CHECK, False)
        self.assertEqual(effective_features(self.contest, self.student),
                         dict(expected, fullscreen=True, idle_check=False))
        self.assertEqual(effective_features(self.contest, self.author.profile), expected)
        override.delete()
        other = create_contest('other', proctor_enabled=True)
        other.proctor_overrides.create(user=self.student, feature=ProctorFeature.FULLSCREEN, enabled=True)
        self.assertEqual(effective_features(self.contest, self.student), dict(expected, idle_check=False))

    def test_feature_queries(self):
        self.override(ProctorFeature.FULLSCREEN, True)
        with self.assertNumQueries(0):
            self.assertEqual(effective_features(self.contest, self.student),
                             dict.fromkeys(ProctorFeature.values, False))
        self.contest.proctor_enabled = self.contest.proctor_protect_statement = True
        with self.assertNumQueries(1):
            self.assertEqual(effective_features(self.contest, self.student),
                             dict.fromkeys(ProctorFeature.values, True))

    def test_enabled_override(self):
        self.contest.proctor_enabled = True
        override = self.override(ProctorFeature.ENABLED, False)
        disabled = dict.fromkeys(ProctorFeature.values, False)
        self.assertEqual(effective_features(self.contest, self.student), disabled)
        override.enabled = True
        override.save()
        self.contest.proctor_enabled = False
        self.assertEqual(effective_features(self.contest, self.student), disabled)

    def test_is_proctored(self):
        participation = create_contest_participation(self.contest, self.student, virtual=0)
        self.assertFalse(participation.is_proctored)
        self.contest.proctor_enabled = True
        self.contest.save()
        self.assertTrue(ContestParticipation.objects.get(pk=participation.pk).is_proctored)
        for virtual in (ContestParticipation.SPECTATE, 1):
            with self.assertNumQueries(0):
                self.assertFalse(ContestParticipation(virtual=virtual).is_proctored)
        self.override(ProctorFeature.ENABLED, False)
        self.assertFalse(ContestParticipation.objects.get(pk=participation.pk).is_proctored)

    def create_session(self):
        participation = create_contest_participation(self.contest, self.student)
        return ProctorSession.objects.create(participation=participation, token='token')

    def test_deletion(self):
        session = self.create_session()
        self.override(ProctorFeature.FULLSCREEN, False)
        for code in ('first', 'second'):
            problem = create_problem(code)
            draft = session.drafts.create(problem=problem)
            draft.ops.create(version=1, started_at=timezone.now(), ops='[]')
        event = session.events.create(kind=ProctorEventKind.LEAVE, at=timezone.now(), problem=problem)
        problem.delete()
        event.refresh_from_db()
        self.assertIsNone(event.problem_id)
        self.assertFalse(ProctorDraft.objects.filter(pk=draft.pk).exists())
        self.assertFalse(ProctorOps.objects.filter(draft_id=draft.pk).exists())
        self.contest.delete()
        for model in (ProctorSession, ProctorEvent, ProctorDraft, ProctorOps, ProctorOverride):
            self.assertFalse(model.objects.exists(), model.__name__)

    def test_uniqueness(self):
        session = self.create_session()
        event = {'kind': ProctorEventKind.START, 'at': timezone.now()}
        session.events.create(client_id='abc', **event)
        with self.assertRaises(IntegrityError), transaction.atomic():
            session.events.create(client_id='abc', **event)
        for _ in range(2):
            session.events.create(client_id=None, **event)
        self.assertEqual(session.events.filter(client_id=None).count(), 2)
        self.override(ProctorFeature.FULLSCREEN, False)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.override(ProctorFeature.FULLSCREEN, True)
        draft = session.drafts.create(problem=create_problem('first'))
        draft.ops.create(version=1, started_at=timezone.now(), ops='[]')
        with self.assertRaises(IntegrityError), transaction.atomic():
            draft.ops.create(version=1, started_at=timezone.now(), ops='[]')
