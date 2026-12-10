"""Test-only synthetic publication for the card-slot walkthrough."""
import uuid

from shelf import grant_authority as ga
from shelf.disclosure import canonical_bytes
from shelf.enhance_contract import EnhanceIntent
from shelf.models import PortableCabinetManifest, SynthesisRun
from shelf.portable_reactions import target_ref


def publish_walkthrough(case):
    """Publish three fictional movies and one fictional book through the normal store."""
    state = case.state
    # Refuse any profile with prior Enhance rows: these cards must never be mixed
    # into an owner's existing publication or used to overwrite its history.
    ga._require(state.publication_revision == 0 and state.active_manifest_ref is None
        and not PortableCabinetManifest.objects.filter(cabinet=state).exists()
        and not SynthesisRun.objects.filter(profile_id=state.profile_id,
            contract_version='enhance/v1').exists(), 'PREVIEW_STALE', 409)

    store = case.enhance._store(case.ref, case.profile_ref, str(case.config.pk))
    current = store.current()
    row = store.admit(EnhanceIntent(str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()),
                                    current.bindings))
    specs = (
        ('movie', 'fixture:movie:walkthrough-01', 'PRIVATE fictional movie card one'),
        ('movie', 'fixture:movie:walkthrough-02', 'PRIVATE fictional movie card two'),
        ('movie', 'fixture:movie:walkthrough-03', 'PRIVATE fictional movie card three'),
        ('book', 'fixture:book:walkthrough-01', 'PRIVATE fictional book card'),
    )
    cards = [dict(key=key, category=category, title=title, medium=category, provider='fixture',
        source_id=key.rsplit(':', 1)[-1], source_url='https://example.invalid/fictional',
        identity_status='fixture_identity_only', evidence_type='fixture_not_live',
        observed_at=case.clock.wall.isoformat(), valid_until=case.expires.isoformat(),
        rights_ref='fixture-no-durable-rights', source_roots=['fixture-only'], facts=[])
        for category, key, title in specs]
    outcomes = [dict(category=category, state='fresh' if category in ('movie', 'book') else 'unavailable',
        candidate_count=sum(card['category'] == category for card in cards),
        code='OK' if category in ('movie', 'book') else 'CAPABILITY_UNAVAILABLE')
        for category in case.enhance.registry.categories]
    # The closed history contract names this result slot "inference"; explicit
    # fixture provenance below makes clear that no model produced this result.
    row = store.checkpoint(str(row.pk), stage='awaiting_preview', outcomes=outcomes,
        metadata={'phase': 'inference', 'submitted_refs': {'signals': [], 'candidates': [
            {'key': card['key'], 'evidence_refs': card['source_roots']} for card in cards]}},
        collection_digest='c' * 64, body_digest='b' * 64, sealed_run_digest='d' * 64)
    row = store.reserve(str(row.pk), body_digest=row.body_digest, expected_revision=row.revision)
    assessments = [dict(candidate_key=card['key'], decision='uncertain', signal_keys=[],
        evidence_refs=card['source_roots'], hypothesis='Synthetic publication only.') for card in cards]
    store.record_result(str(row.pk), canonical_bytes(dict(schema='cabinet-inference-result/v1',
        associations=None, candidate_assessments=assessments)))
    manifest = dict(schema='cabinet-manifest/v1', categories=[dict(category=category,
        state='fresh' if category in ('movie', 'book') else 'unavailable',
        code='OK' if category in ('movie', 'book') else 'CAPABILITY_UNAVAILABLE',
        cards=[card for card in cards if card['category'] == category])
        for category in case.enhance.registry.categories], for_you=[])
    publication = store.publish(str(row.pk), manifest=manifest,
        expected_publication_revision=state.publication_revision, allowed_candidates=cards)
    return {'publication_ref': str(publication.pk), 'publication_revision': publication.publication_revision,
        'targets': {card['key']: target_ref(case.profile_ref, card['key']) for card in cards},
        'keys_by_category': {'movie': [card['key'] for card in cards if card['category'] == 'movie'],
                             'book': [card['key'] for card in cards if card['category'] == 'book']}}
