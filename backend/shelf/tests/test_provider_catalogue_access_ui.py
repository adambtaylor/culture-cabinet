"""Rendered provider controls follow current household acquisition authority."""
import json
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

    def personal_legacy_state(self, profile):
        state = intake.new_state(self.actor.pk, profile.pk)
        intake.merge(state, fiction_cards())
        intake.select_round_v2(state)
        key = state['current'][0]
        state['choices'] = {key: 'interested'}
        intake.select_round_v2(state)
        session = self.client.session
        session[intake.SESSION_KEY] = state
        session.save()
        return state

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

    def test_malformed_denied_export_stops_before_state_load_on_both_post_routes(self):
        profile = self.personal()
        state = self.personal_legacy_state(profile)
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)
        routes = (reverse('provider_action', args=[profile.pk]),
                  reverse('durable_intake_action', args=[profile.pk]))
        for route in routes:
            with self.subTest(route=route), \
                    patch('shelf.provider_views._state', side_effect=AssertionError('loaded export state')), \
                    patch('shelf.durable_intake.IntakeRun.objects.filter',
                          side_effect=AssertionError('queried export history')) as history_query, \
                    patch('shelf.durable_intake.import_state',
                          side_effect=AssertionError('imported legacy choices')) as import_state, \
                    patch('shelf.durable_intake.export_history',
                          side_effect=AssertionError('serialized denied export')) as export_history:
                response = self.client.post(route, {'action': 'export', 'revision': 'invalid',
                    'nonce': state['nonce']})
                self.assertEqual(response.status_code, 404)
                history_query.assert_not_called()
                import_state.assert_not_called()
                export_history.assert_not_called()
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)
        current = self.client.session[intake.SESSION_KEY]
        self.assertNotIn('run_id', current)
        self.assertEqual(current['choices'], state['choices'])

    def test_pre_durable_choices_stay_read_only_for_view_and_export_with_or_without_mutate(self):
        profile = self.personal()
        state = self.personal_legacy_state(profile)
        grant = Grant.objects.get(user=self.actor, profile=profile)
        grant.can_export = True
        grant.save(update_fields=['can_export'])
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)

        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['choice_counts']['interested'], 1)
        self.assertContains(page, 'Export human history (JSON)')
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)
        state = self.client.session[intake.SESSION_KEY]
        self.assertNotIn('run_id', state)
        export = {'action': 'export', 'revision': state['revision'], 'nonce': state['nonce']}
        response = self.client.post(reverse('provider_action', args=[profile.pk]), export)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['runs'], [])
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)

        grant.can_mutate = False
        grant.save(update_fields=['can_mutate'])
        page = self.client.get(f'/profiles/{profile.pk}/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['choice_counts']['interested'], 1)
        self.assertContains(page, 'Export human history (JSON)')
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)
        response = self.client.post(reverse('durable_intake_action', args=[profile.pk]), export)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['runs'], [])
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)

        self.assertEqual(self.client.post(reverse('select_profile'), {'profile_id': '1'}).status_code, 302)
        self.assertEqual(self.client.session['selected_profile_id'], 1)
        self.assertEqual(self.client.post(reverse('select_profile'),
            {'profile_id': str(profile.pk)}).status_code, 302)
        self.assertEqual(self.client.session['selected_profile_id'], profile.pk)
        self.assertEqual(durable_intake.IntakeRun.objects.count(), 0)

    def test_export_expiry_during_receipt_read_returns_conflict_before_serializing(self):
        profile = self.personal()
        run, state, _key = self.personal_run(profile)
        grant = Grant.objects.get(user=self.actor, profile=profile)
        grant.can_export = True
        grant.save(update_fields=['can_export'])
        data = {'action': 'export', 'revision': state['revision'], 'nonce': state['nonce'],
                'run_id': str(run.pk)}

        def expire_during_receipt_read(*_args):
            state['expires_at'] = 0
            return None

        with patch('shelf.provider_views._state', return_value=state), \
                patch('shelf.durable_intake.replay', side_effect=expire_during_receipt_read), \
                patch('shelf.durable_intake.export_history') as serialize_history:
            response = self.client.post(reverse('provider_action', args=[profile.pk]), data)

        self.assertEqual(response.status_code, 409)
        serialize_history.assert_not_called()
