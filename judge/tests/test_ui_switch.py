from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import UISwitch
from judge.models.tests.util import create_contest, create_contest_participation, create_user
from judge.utils.ui_switch import QUESTION_COOKIE, summarize

BOX = 'id="ui-question"'


class UISwitchTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user(username='switcher')
        cls.other = create_user(username='bystander')
        cls.admin = create_user(username='boss', is_superuser=True, is_staff=True)

    def setUp(self):
        self.client.force_login(self.user)

    def switch(self, version, path='/problems/', **query):
        return self.client.get(path, {**query, 'switch_ui': version})

    def go_back(self):
        self.switch('modern')
        self.switch('classic')
        return UISwitch.objects.latest('id')

    def answer(self, switch, **data):
        return self.client.post(reverse('ui_switch_answer', args=[switch.id]), data)

    def shown(self, path='/problems/'):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return BOX in response.content.decode()


class RecordTest(UISwitchTestCase):
    def test_both_directions(self):
        response = self.switch('modern')
        self.assertRedirects(response, '/problems/', fetch_redirect_response=False)
        self.assertEqual(response.cookies['vnoj_ui_version'].value, 'modern')
        self.switch('classic')
        self.assertEqual(list(self.user.profile.ui_switches.order_by('id').values_list('version', 'asked')),
                         [('modern', False), ('classic', True)])

    def test_page_is_stored_without_the_query(self):
        response = self.switch('modern', '/problems/', search='private words')
        self.assertIn('search=private', response['Location'])
        self.assertEqual(UISwitch.objects.get().page, '/problems/')

    def test_same_interface_is_no_switch(self):
        self.switch('classic')
        self.switch('modern')
        self.switch('modern')
        self.assertEqual(UISwitch.objects.count(), 1)

    def test_unknown_interface_is_ignored(self):
        self.switch('other')
        self.assertEqual(UISwitch.objects.count(), 0)

    def test_history_is_only_added_to(self):
        first = self.go_back()
        self.answer(first, reason='read', note='Small text')
        before = list(UISwitch.objects.order_by('id').values())
        for _ in range(3):
            self.go_back()
        rows = list(UISwitch.objects.order_by('id').values())
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[:2], before)

    def test_guest_is_not_recorded(self):
        self.client.logout()
        self.switch('modern')
        response = self.switch('classic')
        self.assertEqual(response.cookies['vnoj_ui_version'].value, 'classic')
        self.assertEqual(UISwitch.objects.count(), 0)
        self.assertFalse(self.shown())

    def test_impersonating_admin_is_not_the_user(self):
        self.client.force_login(self.admin)
        self.client.get(reverse('impersonate-start', args=[self.user.id]))
        self.go_back_quietly()
        self.assertEqual(UISwitch.objects.count(), 0)

    def go_back_quietly(self):
        self.switch('modern')
        self.switch('classic')

    def test_long_path(self):
        self.switch('modern', '/problem/' + 'a' * 400)
        self.assertEqual(len(UISwitch.objects.get().page), 255)

    def test_failure_still_changes_the_interface(self):
        with patch('judge.utils.ui_switch.UISwitch.objects.create', side_effect=RuntimeError), \
                self.assertLogs('judge.ui_switch', 'ERROR'):
            response = self.switch('modern')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cookies['vnoj_ui_version'].value, 'modern')


class QuestionTest(UISwitchTestCase):
    def test_shown_after_going_back(self):
        self.assertFalse(self.shown())
        self.switch('modern')
        self.assertFalse(self.shown())
        self.switch('classic')
        self.assertTrue(self.shown())

    def test_gone_after_an_answer(self):
        switch = self.go_back()
        self.assertEqual(self.answer(switch, reason='bug', note='').status_code, 200)
        self.assertFalse(self.shown())

    def test_not_asked_again_when_closed_without_an_answer(self):
        self.go_back()
        del self.client.cookies[QUESTION_COOKIE]  # what the close button does
        self.assertFalse(self.shown())
        self.go_back()
        self.assertFalse(self.shown())
        self.assertEqual(UISwitch.objects.filter(asked=True).count(), 1)

    def test_not_asked_in_a_contest_nor_later_for_that_switch(self):
        now = timezone.now()
        for proctored in (False, True):
            with self.subTest(proctored=proctored):
                UISwitch.objects.all().delete()
                contest = create_contest(key=f'exam{int(proctored)}', is_visible=True, proctor_enabled=proctored,
                                         start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1))
                profile = self.user.profile
                profile.current_contest = create_contest_participation(contest=contest, user=profile)
                profile.save()
                switch = self.go_back()
                self.assertFalse(switch.asked)
                self.assertFalse(self.shown('/users/'))
                profile.remove_contest()
                self.assertFalse(self.shown('/users/'))

    def test_hidden_once_a_contest_begins(self):
        self.go_back()
        now = timezone.now()
        contest = create_contest(key='late', is_visible=True, start_time=now - timedelta(hours=1),
                                 end_time=now + timedelta(hours=1))
        profile = self.user.profile
        profile.current_contest = create_contest_participation(contest=contest, user=profile)
        profile.save()
        self.assertFalse(self.shown())

    def test_broken_or_foreign_cookie(self):
        foreign = UISwitch.objects.create(user=self.other.profile, version='classic', page='/', asked=True)
        for value in ('', 'x', '-1', '9' * 40, '²', str(foreign.id)):
            with self.subTest(value=value):
                self.client.cookies[QUESTION_COOKIE] = value
                self.assertFalse(self.shown())


class AnswerTest(UISwitchTestCase):
    def test_reason_then_note(self):
        switch = self.go_back()
        self.assertEqual(self.answer(switch, reason='find', note='').status_code, 200)
        self.assertEqual(self.answer(switch, reason='find', note='Where is it?').status_code, 200)
        switch.refresh_from_db()
        self.assertEqual((switch.reason, switch.note), ('find', 'Where is it?'))
        self.assertEqual(self.answer(switch, reason='bug', note='Other').status_code, 409)
        switch.refresh_from_db()
        self.assertEqual((switch.reason, switch.note), ('find', 'Where is it?'))

    def test_invalid(self):
        switch = self.go_back()
        for data in ({}, {'reason': ''}, {'reason': 'nonsense'}, {'reason': 'bug', 'note': 'a' * 256}):
            with self.subTest(data=data):
                self.assertEqual(self.answer(switch, **data).status_code, 400)
        switch.refresh_from_db()
        self.assertEqual((switch.reason, switch.note), ('', ''))
        self.assertEqual(self.answer(switch, reason='bug', note='a' * 255).status_code, 200)

    def test_only_the_own_question(self):
        switch = self.go_back()
        unasked = UISwitch.objects.get(version='modern')
        self.assertEqual(self.answer(unasked, reason='bug').status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.answer(switch, reason='bug').status_code, 404)
        self.client.logout()
        self.assertEqual(self.answer(switch, reason='bug').status_code, 403)
        self.assertEqual(self.client.get(reverse('ui_switch_answer', args=[switch.id])).status_code, 403)


class ResultsTest(UISwitchTestCase):
    def add(self, user, *versions, days=10, page='/problems/', **last):
        for version in versions:
            switch = UISwitch.objects.create(user=user.profile, version=version, page=page)
        UISwitch.objects.filter(user=user.profile).update(time=timezone.now() - timedelta(days=days))
        if last:
            UISwitch.objects.filter(id=switch.id).update(**last)

    def test_counts_people(self):
        self.add(self.user, *['modern', 'classic'] * 5, asked=True, reason='read')
        self.add(self.other, 'modern', 'classic', 'modern')
        self.add(self.admin, 'modern', days=2)
        result = summarize()
        self.assertEqual((result['tried'], result['stayed'], result['left'], result['recent']), (2, 1, 1, 1))
        self.assertEqual([count for _, count in result['reasons']], [0, 0, 1, 0, 0])
        self.assertEqual([count for _, count in result['pages']], [2])
        self.assertEqual(len(result['accounts']), 3)

    def test_unanswered_and_page_groups(self):
        self.add(self.user, 'modern', 'classic', page='/problem/abc/submit', asked=True)
        self.add(self.other, 'modern', 'classic', page='/no/such/page')
        result = summarize()
        self.assertEqual(result['reasons'][-1][1], 1)
        self.assertEqual({str(label): count for label, count in result['pages']}, {'Submit page': 1, 'Other pages': 1})

    def test_page_needs_a_superuser(self):
        url = reverse('ui_switch_results')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_page_in_both_interfaces(self):
        self.client.force_login(self.admin)
        url = reverse('ui_switch_results')
        for version in ('classic', 'modern'):
            self.client.cookies['vnoj_ui_version'] = version
            UISwitch.objects.all().delete()
            self.assertContains(self.client.get(url), 'Nobody has switched')
            self.add(self.user, 'modern', 'classic', asked=True, reason='bug', note='<b>menu</b>')
            page = self.client.get(url)
            self.assertContains(page, '&lt;b&gt;menu&lt;/b&gt;')
            self.assertContains(page, 'switcher')
            self.assertContains(page, 'left: 70%')
