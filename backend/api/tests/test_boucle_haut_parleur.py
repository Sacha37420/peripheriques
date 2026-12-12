"""Chantier « haut-parleur », contrat v3 (§10) : écoute en boucle imposée.

Client I6 (PUT/DELETE `/v1/speakers/<id>/loop`), lecture de `loop` dans l'inventaire (I1 v3),
pont I7 (`/api/bridge/model-speakers/<id>/loop/`), `loop` dans le pont (I4 v4) et dans
`/api/devices/`, routes Keycloak `/api/devices/<slug>/loop/`, journal `SpeakerLoop` et arrêt
de la boucle au retrait du droit « Parler ».

Même patron que les autres suites : vrais JWT RS256, faux lab-media HTTP local qui rend les
formes du contrat (I6 compris). Surtout des cas négatifs.
"""
from __future__ import annotations

import json
import time
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from api import inventory
from api.models import Device, Grant, SpeakerLoop

from .fake_lab_media import closed_port_url, loop_item, output_item, speaker_item
from .helpers import MEMBER, OTHER, bearer, make_token
from .test_haut_parleur import HP, HP2, TALK, SpeakerCase
from .test_webcams import CAM
from .test_webcams_modeles import KEY, MODEL, VIEWER

LOOP_URL = f'/api/bridge/model-speakers/{HP}/loop/'
KC_URL = f'/api/devices/{HP}/loop/'
SOUND = b'\x1aE\xdf\xa3' + b'opus-message' * 50          # « webm » factice
NOT_FOUND = {'detail': 'Not found.'}
MIB = 1024 * 1024
STORED = {'active': True, 'state': 'pending', 'play_count': 0, 'repetitions': None,
          'started_at': '2026-11-27T10:00:00.123456Z', 'duration_s': None, 'error_detail': None}


def audio(data=SOUND, ctype='audio/webm;codecs=opus', name='message.webm'):
    return SimpleUploadedFile(name, data, content_type=ctype)


class LoopCase(SpeakerCase):
    def bridge_post(self, fields=None, key=KEY, url=LOOP_URL, **extra):
        data = {'model_email': MODEL, 'viewer_email': VIEWER, 'audio': audio(),
                'repetitions': ''} if fields is None else fields
        headers = {} if key is None else {'HTTP_AUTHORIZATION': f'Bridge {key}'}
        return self.client.post(url, data=data, **headers, **extra)

    def bridge_delete(self, body=None, key=KEY, url=LOOP_URL, raw=None):
        headers = {} if key is None else {'HTTP_AUTHORIZATION': f'Bridge {key}'}
        data = raw if raw is not None else json.dumps(
            {'model_email': MODEL, 'viewer_email': VIEWER} if body is None else body)
        return self.client.delete(url, data=data, content_type='application/json', **headers)

    def kc_post(self, fields=None, headers=None, url=KC_URL):
        data = {'audio': audio(), 'repetitions': ''} if fields is None else fields
        return self.client.post(url, data=data, **(self.member if headers is None else headers))

    def kc_delete(self, headers=None, url=KC_URL):
        return self.client.delete(url, **(self.member if headers is None else headers))

    def loop_calls(self):
        return [(c[0], c[1], c[2]) for c in self.fake.calls if c[1].startswith('/v1/speakers/')]

    def set_loop(self, loop=..., **item_changes):
        """Remplace `loop` de l'objet haut-parleur du faux lab-media puis resynchronise."""
        item = self.fake.devices[-1]
        assert item['id'] == HP
        if loop is ...:
            item.pop('loop', None)
        else:
            item['loop'] = loop
        item.update(item_changes)
        inventory.invalidate()
        self.admin_list()
        return Device.objects.get(slug=HP)


# ── I1 v3 — lecture et validation de `loop` ──────────────────────────────────

class LoopParsingTests(LoopCase):
    def test_absent_loop_is_none(self):
        """lab-media d'avant la v3, ou aucune boucle posée : None."""
        self.assertIsNone(self.set_loop().loop)
        self.assertIsNone(self.set_loop(None).loop)

    def test_valid_loop_stored_normalized(self):
        raw = loop_item(path='/loops/hp-jack.webm', size=1234, extra=1)
        d = self.set_loop(raw)
        # Champs du contrat seulement (jamais le fichier), date en UTC « Z » à la microseconde.
        self.assertEqual(d.loop, STORED)
        self.assertEqual(d.loop_view(), STORED)

    def test_all_states(self):
        for state, active in (('pending', True), ('playing', True), ('suspended', True),
                              ('finished', False), ('stopped', False), ('error', False)):
            with self.subTest(state=state):
                d = self.set_loop(loop_item(state=state, active=active, play_count=3,
                                            repetitions=10, duration_s=12.4,
                                            started_at='2026-11-27T11:00:00+01:00'))
                self.assertEqual(d.loop, {**STORED, 'state': state, 'active': active,
                                          'play_count': 3, 'repetitions': 10, 'duration_s': 12.4,
                                          'started_at': '2026-11-27T10:00:00Z'})

    def test_error_detail_kept_in_error_only_and_cleaned(self):
        d = self.set_loop(loop_item(state='error', active=False,
                                    error_detail='Message\x00 illisible' + 'x' * 400))
        self.assertTrue(d.loop['error_detail'].startswith('Message illisible'))
        self.assertEqual(len(d.loop['error_detail']), 300)
        d = self.set_loop(loop_item(error_detail='rien à voir'))
        self.assertIsNone(d.loop['error_detail'])

    def test_malformed_loops_are_none(self):
        bad = [
            [], 'playing', 1, True,
            *({k: v for k, v in loop_item().items() if k != missing}
              for missing in loop_item()),                         # chaque clé manquante
            loop_item(active='true'), loop_item(active=1), loop_item(active=None),
            loop_item(state='running'), loop_item(state=None), loop_item(state='PLAYING'),
            # active incohérent avec l'état : jamais « en cours » ni « fini » par erreur.
            loop_item(state='playing', active=False), loop_item(state='finished', active=True),
            loop_item(state='error', active=True), loop_item(state='suspended', active=False),
            loop_item(play_count=-1), loop_item(play_count=1.5), loop_item(play_count=True),
            loop_item(play_count='3'), loop_item(play_count=None),
            loop_item(repetitions=0), loop_item(repetitions=1001), loop_item(repetitions=True),
            loop_item(repetitions='10'), loop_item(repetitions=2.0),
            loop_item(started_at=None), loop_item(started_at='hier'),
            loop_item(started_at='2026-11-27T10:00:00'), loop_item(started_at=1764237600),
            loop_item(duration_s=-1), loop_item(duration_s=float('nan')),
            loop_item(duration_s=float('inf')), loop_item(duration_s='12'),
            loop_item(duration_s=True), loop_item(duration_s=99999),
            loop_item(error_detail=42), loop_item(error_detail=['x']),
        ]
        for raw in bad:
            with self.subTest(raw=raw):
                # Une valeur valide d'abord : un objet devenu illisible ne garde jamais l'ancien.
                self.assertTrue(self.set_loop(loop_item()).loop['active'])
                d = self.set_loop(raw)
                self.assertIsNone(d.loop)
                self.assertIsNone(d.loop_view())
                # Le haut-parleur reste utilisable (droits, chemin, sortie).
                self.assertEqual((d.path_talk, d.state), (TALK, 'idle'))

    def test_webcam_never_has_loop(self):
        cam = next(x for x in self.fake.devices if x['id'] == CAM)
        cam['loop'] = loop_item()
        inventory.invalidate()
        self.admin_list()
        d = Device.objects.get(slug=CAM)
        self.assertIsNone(d.loop)
        self.assertIsNone(d.loop_view())

    def test_loop_does_not_change_output(self):
        d = self.set_loop(loop_item(), output=output_item())
        self.assertTrue(d.output['audible'])
        self.assertEqual(d.loop, STORED)

    def test_active_loop_shortens_inventory_cache(self):
        """Compteur relu toutes les 3 s (§10.8) : cache ramené à 3 s tant qu'une boucle est
        active, 10 s sinon."""
        with override_settings(DEVICE_SYNC_TTL_S=10):
            for loop, resynced in ((None, False), (loop_item(), True),
                                   (loop_item(state='finished', active=False), False)):
                with self.subTest(loop=loop):
                    self.fake.devices[-1]['loop'] = loop
                    inventory.invalidate()
                    t0 = time.monotonic()
                    with mock.patch('api.inventory.time.monotonic', return_value=t0):
                        inventory.sync()
                    self.fake.calls.clear()
                    with mock.patch('api.inventory.time.monotonic', return_value=t0 + 4):
                        inventory.sync()
                    self.assertEqual(bool(self.device_calls()), resynced)


# ── Rendu : /api/devices/ et pont I4 v4 ──────────────────────────────────────

class LoopRenderTests(LoopCase):
    def test_member_device_list_carries_loop(self):
        self.speak_grant()
        self.set_loop(loop_item(state='playing', play_count=2, repetitions=5))
        it = self.client.get('/api/devices/', **self.member).json()[0]
        self.assertEqual(it['loop'], {**STORED, 'state': 'playing', 'play_count': 2,
                                      'repetitions': 5})
        self.set_loop()
        self.assertIsNone(self.client.get('/api/devices/', **self.member).json()[0]['loop'])

    def test_bridge_i4_v4_loop_always_present(self):
        self.speak_grant(email=MODEL)
        sp = self.ask().json()['speakers'][0]
        self.assertEqual(list(sp), ['id', 'label', 'connected', 'state', 'loop', 'paths'])
        self.assertIsNone(sp['loop'])
        self.set_loop(loop_item(state='suspended', play_count=1), output=output_item())
        sp = self.ask().json()['speakers'][0]
        self.assertEqual(list(sp), ['id', 'label', 'connected', 'state', 'output', 'loop',
                                    'paths'])
        self.assertEqual(sp['loop'], {**STORED, 'state': 'suspended', 'play_count': 1})

    def test_bridge_malformed_loop_is_null(self):
        self.speak_grant(email=MODEL)
        self.set_loop(loop_item(state='playing', active=False))
        self.assertIsNone(self.ask().json()['speakers'][0]['loop'])


# ── I7 — pont : imposer ──────────────────────────────────────────────────────

class BridgeLoopPostTests(LoopCase):
    def setUp(self):
        super().setUp()
        self.speak_grant(email=MODEL)

    def test_accepted_201_relayed_and_journaled(self):
        r = self.bridge_post({'model_email': ' Modele@SSOLAB.local ', 'viewer_email': VIEWER,
                              'audio': audio(), 'repetitions': '10'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json(), {**STORED, 'repetitions': 10})
        # I6 : corps brut, Content-Type sans paramètre de codec, répétitions en query.
        self.assertEqual(self.fake.loop_puts, [(HP, 'audio/webm', SOUND, {'repetitions': '10'})])
        row = SpeakerLoop.objects.get()
        self.assertEqual((row.device_id, row.email, row.viewer_email, row.origin, row.size,
                          row.repetitions, row.stopped_at),
                         (HP, MODEL, VIEWER, 'bridge', len(SOUND), 10, None))
        self.assertEqual(Device.objects.get(slug=HP).loop, {**STORED, 'repetitions': 10})

    def test_empty_or_absent_repetitions_means_endless(self):
        for fields in ({'model_email': MODEL, 'viewer_email': VIEWER, 'audio': audio(),
                        'repetitions': ''},
                       {'model_email': MODEL, 'viewer_email': VIEWER, 'audio': audio(),
                        'repetitions': '  '},
                       {'model_email': MODEL, 'viewer_email': VIEWER, 'audio': audio()}):
            with self.subTest(fields=list(fields)):
                self.fake.loop_puts.clear()
                self.fake.devices[-1].pop('loop', None)
                r = self.bridge_post(fields)
                self.assertEqual(r.status_code, 201, r.content)
                self.assertEqual(r.json()['repetitions'], None)
                self.assertEqual(self.fake.loop_puts[0][3], {})

    def test_types_accepted_with_or_without_codec(self):
        for ctype, sent in (('audio/webm', 'audio/webm'), ('audio/ogg;codecs=opus', 'audio/ogg'),
                            ('audio/mp4', 'audio/mp4'), ('AUDIO/MP4; codecs="mp4a.40.2"',
                                                         'audio/mp4')):
            with self.subTest(ctype=ctype):
                self.fake.loop_puts.clear()
                self.fake.devices[-1].pop('loop', None)
                r = self.bridge_post({'model_email': MODEL, 'viewer_email': VIEWER,
                                      'audio': audio(ctype=ctype)})
                self.assertEqual(r.status_code, 201, r.content)
                self.assertEqual(self.fake.loop_puts[0][1], sent)

    def test_cutoff_ignored_by_bridge(self):
        # v3.2 (2026-11-27) : la boucle du pont échappe à la coupure, comme sa parole.
        self.assertEqual(self.cut(True).status_code, 200)
        self.assertEqual(self.bridge_post().status_code, 201)

    def test_bad_missing_key_same_404_no_call(self):
        tok = make_token(MEMBER)
        responses = [
            self.bridge_post(key=None),
            self.bridge_post(key=''),
            self.bridge_post(key='x' * 64),
            self.bridge_post(key=KEY + 'x'),
            self.bridge_post(key=None, HTTP_AUTHORIZATION=f'Bearer {tok}'),
            self.bridge_post(key=None, HTTP_AUTHORIZATION=KEY),
            self.client.get(LOOP_URL),
            self.client.put(LOOP_URL),
            self.bridge_delete(key=None),
            self.bridge_delete(key='nope'),
        ]
        for r in responses:
            self.assertEqual((r.status_code, r.json()), (404, NOT_FOUND))
        with override_settings(PERIPHERIQUES_BRIDGE_KEY=''):
            r = self.bridge_post(key='')
            self.assertEqual((r.status_code, r.json()), (404, NOT_FOUND))
        self.assertEqual(self.loop_calls(), [])
        self.assertFalse(SpeakerLoop.objects.exists())

    def test_model_without_right_same_404(self):
        Grant.objects.filter(email=MODEL).delete()
        self.speak_grant(email=OTHER)
        self.speak_grant(email=VIEWER)                   # le droit du watcher ne compte pas
        self.grant(CAM, email=MODEL, video=True)         # ni un droit vidéo du modèle
        cases = [
            self.bridge_post(),
            self.bridge_post(url='/api/bridge/model-speakers/hp-inconnu/loop/'),
            self.bridge_post(url=f'/api/bridge/model-speakers/{CAM}/loop/'),
            self.bridge_delete(),
        ]
        for r in cases:
            self.assertEqual((r.status_code, r.json()), (404, NOT_FOUND))
        self.assertEqual(self.loop_calls(), [])

    def test_right_on_other_speaker_only_404(self):
        self.plug(speaker_item(HP2, model='Salon'))
        inventory.invalidate()
        self.admin_list()
        Grant.objects.filter(email=MODEL).delete()
        self.speak_grant(HP2, email=MODEL)
        r = self.bridge_post()
        self.assertEqual((r.status_code, r.json()), (404, NOT_FOUND))
        r = self.bridge_post(url=f'/api/bridge/model-speakers/{HP2}/loop/')
        self.assertEqual(r.status_code, 201)
        self.assertEqual([p[0] for p in self.fake.loop_puts], [HP2])

    def test_speaker_since_null_404(self):
        Grant.objects.filter(email=MODEL).update(speaker_since=None)
        self.assertEqual(self.bridge_post().status_code, 404)

    def test_lab_media_refusals_relayed(self):
        for code, error in ((409, 'loop_busy'), (413, 'too_large'), (415, 'unsupported_media'),
                            (400, 'bad_repetitions')):
            with self.subTest(code=code):
                self.fake.loop_status = code
                r = self.bridge_post()
                self.assertEqual(r.status_code, code)
                self.assertEqual(r.json()['error'], error)
                self.assertTrue(r.json()['detail'])
        self.assertFalse(SpeakerLoop.objects.exists())

    def test_second_loop_is_busy_409(self):
        self.assertEqual(self.bridge_post().status_code, 201)
        r = self.bridge_post()
        self.assertEqual((r.status_code, r.json()['error']), (409, 'loop_busy'))
        self.assertEqual(SpeakerLoop.objects.count(), 1)

    def test_lab_media_down_or_without_i6_is_502(self):
        cases = {
            'injoignable': dict(MEDIA_API_URL=closed_port_url()),
        }
        for name, settings_ in cases.items():
            with self.subTest(name), override_settings(**settings_):
                r = self.bridge_post()
                self.assertEqual((r.status_code, r.json()['error']), (502, 'media_unavailable'))
        # lab-media d'avant I6 : 404 sur la route ⇒ 502, jamais « haut-parleur inconnu ».
        self.fake.loop_route = False
        r = self.bridge_post()
        self.assertEqual((r.status_code, r.json()['error']), (502, 'media_unavailable'))
        self.fake.loop_route = True
        for code in (500, 503, 404):
            with self.subTest(code=code):
                self.fake.loop_status = code
                r = self.bridge_post()
                self.assertEqual(r.status_code, 502)
        self.assertFalse(SpeakerLoop.objects.exists())

    def test_garbage_201_body_gives_null_loop(self):
        self.fake.garbage = True
        r = self.bridge_post()
        self.assertEqual(r.status_code, 201)
        self.assertIsNone(r.json())
        self.assertEqual(SpeakerLoop.objects.count(), 1)

    def test_local_form_checks_no_call(self):
        big = b'\0' * (5 * MIB + 1)
        cases = [
            (413, 'too_large', {'model_email': MODEL, 'viewer_email': VIEWER,
                                'audio': audio(big)}),
            (415, 'unsupported_media', {'model_email': MODEL, 'viewer_email': VIEWER,
                                        'audio': audio(ctype='text/plain')}),
            (415, 'unsupported_media', {'model_email': MODEL, 'viewer_email': VIEWER,
                                        'audio': audio(ctype='video/webm')}),
            (415, 'unsupported_media', {'model_email': MODEL, 'viewer_email': VIEWER,
                                        'audio': audio(ctype='audio/mpeg')}),
            (400, 'bad_request', {'model_email': MODEL, 'viewer_email': VIEWER,
                                  'audio': audio(b'')}),
        ]
        for reps in ('0', '1001', 'abc', '1.5', '-3', '10 fois', '00001001'):
            cases.append((400, 'bad_repetitions', {'model_email': MODEL, 'viewer_email': VIEWER,
                                                   'audio': audio(), 'repetitions': reps}))
        cases.append((400, 'bad_repetitions', {'model_email': MODEL, 'viewer_email': VIEWER,
                                               'audio': audio(), 'repetitions': ['2', '3']}))
        for code, error, fields in cases:
            with self.subTest(error=error, fields=fields.get('repetitions')):
                r = self.bridge_post(fields)
                self.assertEqual((r.status_code, r.json()['error']), (code, error))
        self.assertEqual(self.loop_calls(), [])

    def test_bounds_of_repetitions_accepted(self):
        for reps in ('1', '1000'):
            with self.subTest(reps=reps):
                self.fake.devices[-1].pop('loop', None)
                self.assertEqual(self.bridge_post({'model_email': MODEL, 'viewer_email': VIEWER,
                                                   'audio': audio(), 'repetitions': reps})
                                 .status_code, 201)

    def test_exactly_5_mib_accepted(self):
        r = self.bridge_post({'model_email': MODEL, 'viewer_email': VIEWER,
                              'audio': audio(b'\1' * (5 * MIB))})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(self.fake.loop_puts[0][2]), 5 * MIB)

    def test_announced_too_long_refused_before_reading(self):
        r = self.bridge_post(CONTENT_LENGTH=str(6 * MIB))
        self.assertEqual((r.status_code, r.json()['error']), (413, 'too_large'))
        self.assertEqual(self.loop_calls(), [])

    def test_bad_bodies_400(self):
        good = {'model_email': MODEL, 'viewer_email': VIEWER}
        cases = [
            {'viewer_email': VIEWER, 'audio': audio()},
            {'model_email': MODEL, 'audio': audio()},
            {**good},                                                       # sans fichier
            {**good, 'audio': audio(), 'extra': '1'},
            {**good, 'audio': audio(), 'son': audio()},
            {**good, 'audio': [audio(), audio()]},
            {'model_email': 'pas-un-email', 'viewer_email': VIEWER, 'audio': audio()},
            {'model_email': MODEL, 'viewer_email': '', 'audio': audio()},
            {'model_email': [MODEL, OTHER], 'viewer_email': VIEWER, 'audio': audio()},
            {**good, 'audio': 'pas un fichier'},
        ]
        for fields in cases:
            with self.subTest(fields=sorted(fields)):
                self.assertEqual(self.bridge_post(fields).status_code, 400)
        # JSON au lieu du multipart.
        r = self.client.post(LOOP_URL, data=json.dumps(good), content_type='application/json',
                             HTTP_AUTHORIZATION=f'Bridge {KEY}')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.loop_calls(), [])

    def test_method_not_allowed_with_key(self):
        r = self.client.get(LOOP_URL, HTTP_AUTHORIZATION=f'Bridge {KEY}')
        self.assertEqual(r.status_code, 405)
        self.assertEqual(r['Allow'], 'POST, DELETE')

    def test_journal_has_emails_id_size_never_key_nor_content(self):
        secret = b'contenu-secret-du-message'
        with self.assertLogs('api', level='INFO') as logs:
            self.bridge_post({'model_email': MODEL, 'viewer_email': VIEWER,
                              'audio': audio(secret, name='nom-secret.webm')})
            self.bridge_post()                                # 409 : journalisé aussi
            self.bridge_delete()
        text = '\n'.join(logs.output)
        for needle in (MODEL, VIEWER, HP, str(len(secret))):
            self.assertIn(needle, text)
        for leak in (KEY, secret.decode(), 'nom-secret'):
            self.assertNotIn(leak, text)


# ── I7 — pont : arrêter ──────────────────────────────────────────────────────

class BridgeLoopDeleteTests(LoopCase):
    def setUp(self):
        super().setUp()
        self.speak_grant(email=MODEL)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.calls.clear()

    def test_delete_204_and_journal(self):
        r = self.bridge_delete({'model_email': MODEL, 'viewer_email': 'autre@dev2.local'})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.loop_calls(), [('DELETE', f'/v1/speakers/{HP}/loop', {})])
        row = SpeakerLoop.objects.get()
        self.assertEqual((row.stop_reason, row.stopped_by), ('stopped', MODEL))
        self.assertIsNotNone(row.stopped_at)
        # Dernier état connu mis à jour sans attendre l'inventaire.
        self.assertEqual(Device.objects.get(slug=HP).loop,
                         {**STORED, 'active': False, 'state': 'stopped'})

    def test_delete_idempotent(self):
        self.assertEqual(self.bridge_delete().status_code, 204)
        self.assertEqual(self.bridge_delete().status_code, 204)

    def test_delete_allowed_during_cutoff(self):
        self.cut(True)
        self.assertEqual(self.bridge_delete().status_code, 204)

    def test_delete_502(self):
        self.fake.loop_route = False
        r = self.bridge_delete()
        self.assertEqual((r.status_code, r.json()['error']), (502, 'media_unavailable'))
        self.fake.loop_route = True
        with override_settings(MEDIA_API_URL=closed_port_url()):
            self.assertEqual(self.bridge_delete().status_code, 502)
        self.assertIsNone(SpeakerLoop.objects.get().stopped_at)

    def test_delete_bad_bodies_400(self):
        for raw in ('', 'pas du json', '[]', json.dumps({'model_email': MODEL}),
                    json.dumps({'model_email': MODEL, 'viewer_email': VIEWER, 'x': 1}),
                    json.dumps({'model_email': 'x', 'viewer_email': VIEWER})):
            with self.subTest(raw=raw):
                self.assertEqual(self.bridge_delete(raw=raw).status_code, 400)
        self.assertEqual(self.loop_calls(), [])


# ── Retrait du droit « Parler » ⇒ arrêt de la boucle ─────────────────────────

class LoopRevocationTests(LoopCase):
    def test_revoking_model_stops_its_bridge_loop(self):
        g = self.speak_grant(email=MODEL)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.calls.clear()
        self.assertEqual(self.client.delete(f'/api/grants/{g.id}/', **self.admin).status_code,
                         204)
        self.assertEqual(self.loop_calls(), [('DELETE', f'/v1/speakers/{HP}/loop', {})])
        row = SpeakerLoop.objects.get()
        self.assertEqual(row.stop_reason, 'revoked')
        self.assertIsNotNone(row.stopped_at)

    def test_revoking_keycloak_user_stops_their_loop(self):
        g = self.speak_grant()
        self.assertEqual(self.kc_post().status_code, 201)
        self.fake.calls.clear()
        self.client.delete(f'/api/grants/{g.id}/', **self.admin)
        self.assertEqual(self.loop_calls(), [('DELETE', f'/v1/speakers/{HP}/loop', {})])

    def test_revoking_someone_else_does_not_stop(self):
        self.speak_grant(email=MODEL)
        other = self.speak_grant(email=OTHER)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.calls.clear()
        self.client.delete(f'/api/grants/{other.id}/', **self.admin)
        self.assertEqual(self.loop_calls(), [])
        self.assertIsNone(SpeakerLoop.objects.get().stopped_at)

    def test_revoking_after_a_newer_loop_by_someone_else_does_not_stop_it(self):
        g = self.speak_grant(email=MODEL)
        self.speak_grant()
        self.assertEqual(self.bridge_post().status_code, 201)
        self.assertEqual(self.kc_delete().status_code, 204)        # MEMBER arrête…
        self.assertEqual(self.kc_post().status_code, 201)          # … puis impose la sienne
        self.fake.calls.clear()
        self.client.delete(f'/api/grants/{g.id}/', **self.admin)
        self.assertEqual(self.loop_calls(), [])

    def test_revocation_on_already_stopped_loop_does_nothing(self):
        g = self.speak_grant(email=MODEL)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.assertEqual(self.bridge_delete().status_code, 204)
        self.fake.calls.clear()
        self.client.delete(f'/api/grants/{g.id}/', **self.admin)
        self.assertEqual(self.loop_calls(), [])

    def test_lab_media_down_at_revocation_still_revokes(self):
        g = self.speak_grant(email=MODEL)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.loop_status = 503
        self.assertEqual(self.client.delete(f'/api/grants/{g.id}/', **self.admin).status_code,
                         204)
        self.assertFalse(Grant.objects.filter(pk=g.pk).exists())
        self.assertIsNone(SpeakerLoop.objects.get().stopped_at)

    def test_revocation_also_kicks_talker(self):
        g = self.speak_grant(email=MODEL)
        self.assertEqual(self.publish(token=self.ticket(), sid='w1'), 200)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.client.delete(f'/api/grants/{g.id}/', **self.admin)
        self.assertIn('/v1/sessions/webrtc/w1/kick', self.fake.kicks())
        self.assertIn(('DELETE', f'/v1/speakers/{HP}/loop', {}), self.loop_calls())


# ── Routes Keycloak (page Direct) ────────────────────────────────────────────

class KeycloakLoopTests(LoopCase):
    def test_impose_with_right(self):
        self.speak_grant()
        r = self.kc_post({'audio': audio(ctype='audio/mp4'), 'repetitions': '3'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json(), {**STORED, 'repetitions': 3})
        self.assertEqual(self.fake.loop_puts, [(HP, 'audio/mp4', SOUND, {'repetitions': '3'})])
        row = SpeakerLoop.objects.get()
        self.assertEqual((row.email, row.viewer_email, row.origin), (MEMBER, '', 'keycloak'))
        it = self.client.get('/api/devices/', **self.member).json()[0]
        self.assertEqual(it['loop']['state'], 'pending')

    def test_impose_refused_without_right_or_unknown(self):
        self.speak_grant(email=OTHER)
        self.grant(CAM, video=True)
        r = self.kc_post()
        self.assertEqual((r.status_code, r.json()['error']), (403, 'forbidden'))
        self.assertEqual(self.kc_post(url='/api/devices/hp-inconnu/loop/').status_code, 404)
        self.assertEqual(self.kc_post(url=f'/api/devices/{CAM}/loop/').status_code, 404)
        self.assertEqual(self.loop_calls(), [])

    def test_impose_blocked_by_cutoff_stop_allowed(self):
        self.speak_grant()
        self.assertEqual(self.kc_post().status_code, 201)
        self.cut(True)
        self.fake.devices[-1]['loop'] = None
        self.fake.calls.clear()
        r = self.kc_post()
        self.assertEqual((r.status_code, r.json()['error']), (403, 'cutoff'))
        self.assertFalse([c for c in self.loop_calls() if c[0] == 'PUT'])
        # La coupure a arrêté la boucle ; l'arrêter encore reste permis (idempotent).
        self.assertEqual(self.kc_delete().status_code, 204)
        self.cut(False)
        self.assertEqual(self.kc_post().status_code, 201)

    def test_any_speaker_holder_may_stop(self):
        self.speak_grant(email=MODEL)
        self.speak_grant(email=OTHER)
        self.assertEqual(self.bridge_post().status_code, 201)
        r = self.kc_delete(headers=bearer(make_token(OTHER)))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(SpeakerLoop.objects.get().stopped_by, OTHER)

    def test_stop_refused_without_right(self):
        self.speak_grant(email=MODEL)
        self.grant(CAM, video=True)                 # MEMBER : vidéo ailleurs, pas « Parler »
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.calls.clear()
        self.assertEqual(self.kc_delete().status_code, 403)
        self.assertEqual(self.loop_calls(), [])

    def test_bad_tokens_refused(self):
        self.speak_grant()
        for headers in ({}, bearer(make_token(MEMBER, azp='admin-cli')),
                        bearer(make_token(MEMBER, foreign_key=True)),
                        bearer(make_token(MEMBER, exp_delta=-10)),
                        {'HTTP_AUTHORIZATION': f'Bridge {KEY}'}):
            self.assertIn(self.kc_post(headers=headers).status_code, (401, 403))
            self.assertIn(self.kc_delete(headers=headers).status_code, (401, 403))
        self.assertEqual(self.loop_calls(), [])

    def test_refusals_relayed_and_502(self):
        self.speak_grant()
        for code, error in ((409, 'loop_busy'), (413, 'too_large'), (415, 'unsupported_media'),
                            (400, 'bad_repetitions')):
            with self.subTest(code=code):
                self.fake.loop_status = code
                r = self.kc_post()
                self.assertEqual((r.status_code, r.json()['error']), (code, error))
        self.fake.loop_status = None
        self.fake.loop_route = False
        self.assertEqual(self.kc_post().status_code, 502)
        self.assertEqual(self.kc_delete().status_code, 502)

    def test_local_form_checks(self):
        self.speak_grant()
        cases = [
            (413, {'audio': audio(b'\0' * (5 * MIB + 1))}),
            (415, {'audio': audio(ctype='application/octet-stream')}),
            (400, {'audio': audio(), 'repetitions': '0'}),
            (400, {'audio': audio(), 'repetitions': 'x'}),
            (400, {'repetitions': '3'}),
            (400, {'audio': audio(), 'model_email': MODEL}),
        ]
        for code, fields in cases:
            with self.subTest(code=code, fields=sorted(fields)):
                self.assertEqual(self.kc_post(fields).status_code, code)
        r = self.client.post(KC_URL, data=json.dumps({'repetitions': 3}),
                             content_type='application/json', **self.member)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.loop_calls(), [])


# ── Le hook n'est pas concerné ───────────────────────────────────────────────

class HookUntouchedTests(LoopCase):
    def test_active_loop_does_not_block_or_open_publish(self):
        self.speak_grant()
        self.assertEqual(self.kc_post().status_code, 201)
        self.assertEqual(self.publish(sid='p-loop'), 200)
        self.assertNotEqual(self.publish(token=make_token(OTHER), sid='p-other'), 200)


class CutoffStopsLoopsTests(LoopCase):
    """v3.2 (2026-11-27) : activer la coupure arrête les boucles de la page Direct ; celles du
    pont y échappent."""

    def setUp(self):
        super().setUp()
        self.speak_grant()
        self.assertEqual(self.kc_post().status_code, 201)
        self.fake.calls.clear()

    def test_bridge_loop_survives_cutoff(self):
        self.kc_delete()
        self.speak_grant(email=MODEL)
        self.assertEqual(self.bridge_post().status_code, 201)
        self.fake.calls.clear()
        r = self.cut(True)
        self.assertNotIn('loops', r.json()['media_errors'])
        self.assertFalse([c for c in self.loop_calls() if c[0] == 'DELETE'])
        latest = SpeakerLoop.objects.order_by('-id').first()
        self.assertEqual((latest.origin, latest.stopped_at), ('bridge', None))

    def test_bridge_put_during_activation_not_stopped(self):
        self.kc_delete()
        self.speak_grant(email=MODEL)
        self.fake.calls.clear()
        with mock.patch('api.loops.Cutoff.is_active', return_value=True):
            self.assertEqual(self.bridge_post().status_code, 201)
        self.assertEqual([c[0] for c in self.loop_calls()], ['PUT'])

    def test_activation_stops_direct_loop_and_journals_cutoff(self):
        r = self.cut(True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('loops', r.json()['media_errors'])
        self.assertIn(('DELETE', f'/v1/speakers/{HP}/loop', {}), self.loop_calls())
        row = SpeakerLoop.objects.get()
        self.assertEqual(row.stop_reason, 'cutoff')
        self.assertIsNotNone(row.stopped_at)
        self.assertEqual(Device.objects.get(slug=HP).loop,
                         {**STORED, 'active': False, 'state': 'stopped'})

    def test_every_speaker_gets_a_delete_even_without_known_loop(self):
        Device.objects.filter(slug=HP).update(loop=None)        # dernier état connu périmé
        self.cut(True)
        self.assertIn(('DELETE', f'/v1/speakers/{HP}/loop', {}), self.loop_calls())

    def test_finished_loop_not_relabelled(self):
        row = SpeakerLoop.objects.get()
        row.stopped_at, row.stop_reason = row.started_at, 'stopped'
        row.save()
        self.cut(True)
        self.assertEqual(SpeakerLoop.objects.get().stop_reason, 'stopped')

    def test_lab_media_failure_reported_and_replayable(self):
        self.fake.loop_status = 500
        r = self.cut(True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('loops', r.json()['media_errors'])
        self.assertIsNone(SpeakerLoop.objects.get().stopped_at)
        # Coupure active malgré l'échec (fail closed) ; rejouer l'activation réessaie.
        self.assertEqual(self.kc_post().status_code, 403)
        self.fake.loop_status = None
        r = self.cut(True)
        self.assertNotIn('loops', r.json()['media_errors'])
        self.assertEqual(SpeakerLoop.objects.get().stop_reason, 'cutoff')

    def test_lifting_cutoff_does_not_restart_loop(self):
        self.cut(True)
        self.fake.calls.clear()
        self.cut(False)
        self.assertFalse([c for c in self.loop_calls() if c[0] == 'PUT'])

    def test_cutoff_activated_during_put_stops_new_loop(self):
        self.kc_delete()
        self.fake.calls.clear()
        # Coupure inactive aux contrôles d'avant le PUT (vue puis impose), active juste après
        # (activation concurrente) : la boucle acceptée par lab-media est arrêtée aussitôt.
        with mock.patch('api.models.Cutoff.is_active', side_effect=[False, False, True]):
            r = self.kc_post()
        self.assertEqual((r.status_code, r.json()['error']), (403, 'cutoff'))
        self.assertEqual([c[0] for c in self.loop_calls()], ['PUT', 'DELETE'])
        latest = SpeakerLoop.objects.order_by('-id').first()
        self.assertEqual(latest.stop_reason, 'cutoff')
