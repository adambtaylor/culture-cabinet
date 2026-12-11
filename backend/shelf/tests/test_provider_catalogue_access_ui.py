"""Rendered provider controls follow current household acquisition authority."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase, override_settings
from django.urls import reverse

from shelf import durable_intake, intake
from shelf.models import Grant, Profile
from shelf.tests.test_durable_intake import fiction_cards


@override_settings(ROOT_URLCONF='cabinet.provider_urls', ALLOWED_HOSTS=['testserver'])
class ProviderCatalogueAccessUITests(TestCase):
    def setUp(self):
        self.actor = get_user_model().objects.create_user(pk=1, username='synthetic-access-owner')
        self.owner = Profile.objects.create(pk=1, kind='owner', active=True, label='Owner')
        Grant.objects.create(user=self.actor, profile=self.owner, can_view=True, can_select=True)
        self.client.force_login(self.actor)
        self.client.post('/profiles/select/', {'profile_id': '1'})

    def personal(self):
        profile = Profile.objects.create(kind='personal', owner=self.actor,
            active=True, label='Private')
        Grant.objects.create(user=self.actor, profile=profile, can_view=True,
            can_select=True, can_mutate=True)
        self.client.post('/profiles/select/', {'profile_id': str(profile.pk)})
        return profile

    def personal_run(self, profile):
        run = durable_intake.new_run(self.actor, profile.pk)
        state = durable_intake.hydrate(run)
        intake.merge(state, fiction_cards())
        state['started'] = True
        intake.select_round_v2(state)
        key = state['current'][0]
        session = self.client.session
        session[intake.SESSION_KEY] = state
        session.save()
        return run, state, key

    def test_fresh_personal_catalogue_hides_acquisition_and_owner_keeps_controls(self):
        owner_page = self.client.get('/profiles/1/')
        self.assertContains(owner_page, 'Start discovery')
        self.assertContains(owner_page, 'Fetch graphic novels')
        self.assertContains(owner_page, 'Search catalogue')
        profile = self.personal()
        page = self.client.get(f'/profiles/{profile.pk}/')
        for label in ('Start discovery', 'Fetch graphic novels', 'Search catalogue',
                      'Explore TMDB neighbors'):
            self.assertNotContains(page, label)
        self.assertContains(page, 'Provider search, browse, discovery and neighbor acquisition require')
        self.assertContains(page, 'Continue with durable intake')

    def test_active_personal_run_keeps_history_controls_and_hides_refresh(self):
        profile = self.personal()
        run = durable_intake.new_run(self.actor, profile.pk)
        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertContains(page, 'Continue current run')
        self.assertNotContains(page, 'Export human history (JSON)')
        for label in ('Refresh source metadata', 'Start discovery', 'Fetch graphic novels',
                      'Search catalogue', 'Explore TMDB neighbors'):
            self.assertNotContains(page, label)
        self.assertEqual(page.context['run_id'], str(run.pk))

    def test_revoked_personal_mutation_denies_http_and_service_writes_but_preserves_view(self):
        profile = self.personal()
        run, state, key = self.personal_run(profile)
        grant = Grant.objects.get(user=self.actor, profile=profile)
        grant.can_mutate = False
        grant.save(update_fields=['can_mutate'])

        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['run_id'], str(run.pk))
        before = (run.revision, run.nonce, run.history, run.receipts,
                  durable_intake.IntakeRun.objects.count())
        data = {'action': 'choose', 'revision': state['revision'], 'nonce': state['nonce'],
                'run_id': str(run.pk), 'candidate_id': key, 'choice': 'interested'}
        self.assertEqual(self.client.post(reverse('provider_action', args=[profile.pk]), data).status_code, 404)

        with self.assertRaises(Http404):
            durable_intake.new_run(self.actor, profile.pk)
        with self.assertRaises(Http404):
            durable_intake.commit(actor=self.actor, profile_id=profile.pk, run_id=run.pk,
                revision=state['revision'], nonce=state['nonce'],
                payload={'action': 'choose', 'candidate_id': key, 'choice': 'interested'}, state=state)
        legacy_state = intake.new_state(self.actor.pk, profile.pk)
        intake.merge(legacy_state, fiction_cards())
        legacy_key = next(iter(legacy_state['candidates']))
        legacy_state['choices'] = {legacy_key: 'interested'}
        with self.assertRaises(Http404):
            durable_intake.import_state(actor=self.actor, profile_id=profile.pk,
                state=legacy_state, session_key='synthetic-session')

        run.refresh_from_db()
        self.assertEqual((run.revision, run.nonce, run.history, run.receipts,
                          durable_intake.IntakeRun.objects.count()), before)

    def test_personal_export_checks_grant_before_receipt_or_history_read(self):
        profile = self.personal()
        run, state, key = self.personal_run(profile)
        run, _receipt = durable_intake.commit(actor=self.actor, profile_id=profile.pk,
            run_id=run.pk, revision=state['revision'], nonce=state['nonce'],
            payload={'action': 'choose', 'candidate_id': key, 'choice': 'interested'}, state=state)
        state = durable_intake.hydrate(run, state)
        session = self.client.session
        session[intake.SESSION_KEY] = state
        session.save()

        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Export human history (JSON)')
        before = (run.revision, run.nonce, run.history, run.receipts)
        data = {'action': 'export', 'revision': state['revision'], 'nonce': state['nonce'],
                'run_id': str(run.pk)}

        with patch('shelf.durable_intake.IntakeRun.objects.filter',
                   side_effect=AssertionError('unauthorized export read history')) as history_query:
            with self.assertRaises(Http404):
                durable_intake.export_history(self.actor, profile.pk)
            history_query.assert_not_called()
        self.assertEqual(self.client.post(reverse('provider_action', args=[profile.pk]), data).status_code, 404)
        run.refresh_from_db()
        self.assertEqual((run.revision, run.nonce, run.history, run.receipts), before)

        grant = Grant.objects.get(user=self.actor, profile=profile)
        grant.can_export = True
        grant.can_mutate = False
        grant.save(update_fields=['can_export', 'can_mutate'])
        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertContains(page, 'Export human history (JSON)')
        exported = durable_intake.export_history(self.actor, profile.pk)
        self.assertEqual(exported['runs'][0]['history'], run.history)
        response = self.client.post(reverse('provider_action', args=[profile.pk]), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        run.refresh_from_db()
        self.assertEqual((run.revision, run.nonce, run.history, run.receipts), before)
