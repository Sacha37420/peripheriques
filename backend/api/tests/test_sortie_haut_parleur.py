"""Chantier « haut-parleur », contrat v2 (§9) : état réel de la sortie d'un haut-parleur.

`output` de l'inventaire (I1 v2) validé strictement et stocké (`Device.output`), `audible`
recopié — jamais recalculé — mais forcé à faux hors idle/talking ; rendu au frontend
(`/api/devices/`, `/api/admin/devices/`) et au pont (I4 v3) ; le hook ne le consulte jamais.
Surtout des cas négatifs : tout `output` douteux devient « inconnu », donc non audible.
"""
from __future__ import annotations

from api import inventory
from api.models import Device

from .fake_lab_media import device_item, output_item, speaker_item
from .test_haut_parleur import HP, TALK, SpeakerCase
from .test_webcams import CAM
from .test_webcams_modeles import MODEL

STORED = {'plugged': True, 'volume_pct': 80, 'muted': False, 'auto_muted_by': None,
          'audible': True, 'min_volume_pct': 20, 'checked_at': '2026-11-26T10:00:00.123456Z'}


class OutputCase(SpeakerCase):
    def set_output(self, output=..., **item_changes):
        """Remplace l'objet haut-parleur du faux lab-media puis resynchronise."""
        item = self.fake.devices[-1]
        assert item['id'] == HP
        if output is ...:
            item.pop('output', None)
        else:
            item['output'] = output
        item.update(item_changes)
        inventory.invalidate()
        self.admin_list()
        return Device.objects.get(slug=HP)


# ── I1 v2 — lecture et validation ────────────────────────────────────────────

class OutputParsingTests(OutputCase):
    def test_absent_output_is_unknown(self):
        """lab-media d'avant la v2 : aucune sortie connue ⇒ None, jamais audible."""
        d = self.set_output()
        self.assertIsNone(d.output)
        self.assertIsNone(d.output_view())

    def test_valid_output_stored_normalized(self):
        raw = output_item()
        raw.update(pcm='plughw:CARD=PCH,DEV=0', card='PCH', error_detail='x', extra=1)
        d = self.set_output(raw)
        # Champs du contrat seulement (pcm, carte… jamais recopiés), date ramenée en UTC « Z ».
        self.assertEqual(d.output, STORED)
        self.assertEqual(d.output_view(), STORED)

    def test_offset_date_converted_to_utc(self):
        d = self.set_output(output_item(checked_at='2026-11-26T11:00:00+01:00'))
        self.assertEqual(d.output['checked_at'], '2026-11-26T10:00:00Z')

    def test_audible_copied_not_recomputed(self):
        # lab-media dit non audible alors que tout semble bon : on recopie « non ».
        self.assertFalse(self.set_output(output_item(audible=False)).output['audible'])
        # Et inversement : le seuil et le calcul vivent chez lab-media (§9.8).
        d = self.set_output(output_item(volume_pct=10, audible=True))
        self.assertTrue(d.output['audible'])

    def test_nulls_allowed_where_the_contract_allows_them(self):
        d = self.set_output(output_item(plugged=None, volume_pct=None, muted=None,
                                        auto_muted_by='Front Headphone Jack', audible=False))
        self.assertEqual(d.output, {**STORED, 'plugged': None, 'volume_pct': None,
                                    'muted': None, 'auto_muted_by': 'Front Headphone Jack',
                                    'audible': False})

    def test_decimal_volume_and_bounds_accepted(self):
        self.assertEqual(self.set_output(output_item(volume_pct=0)).output['volume_pct'], 0)
        self.assertEqual(self.set_output(output_item(volume_pct=100)).output['volume_pct'], 100)
        self.assertEqual(self.set_output(output_item(volume_pct=79.5)).output['volume_pct'], 79.5)

    def test_malformed_outputs_are_unknown(self):
        bad = [
            [], 'audible', 1, True,
            *({k: v for k, v in output_item().items() if k != missing}
              for missing in output_item()),                       # chaque clé manquante
            output_item(plugged='yes'), output_item(plugged=1), output_item(muted=0),
            output_item(muted='false'), output_item(audible=None), output_item(audible='true'),
            output_item(audible=1),
            output_item(volume_pct=101), output_item(volume_pct=-1), output_item(volume_pct=True),
            output_item(volume_pct='80'), output_item(volume_pct=float('nan')),
            output_item(volume_pct=float('inf')),
            output_item(min_volume_pct=None), output_item(min_volume_pct=120),
            output_item(min_volume_pct=False),
            output_item(auto_muted_by=''), output_item(auto_muted_by='   '),
            output_item(auto_muted_by='x' * 65), output_item(auto_muted_by='Line\nOut'),
            output_item(auto_muted_by=42), output_item(auto_muted_by=['Front Headphone Jack']),
            output_item(checked_at='hier'), output_item(checked_at='2026-11-26 10:00:00Z'),
            output_item(checked_at='2026-11-26T10:00:00'), output_item(checked_at='2026-11-26'),
            output_item(checked_at='2026-13-40T10:00:00Z'), output_item(checked_at=1764150000),
            output_item(checked_at='2026-11-26T10:00:00.1234567890Z'),
        ]
        for raw in bad:
            with self.subTest(raw=raw):
                # Une valeur valide d'abord : une sortie devenue illisible ne garde jamais
                # l'ancien « audible ».
                self.assertTrue(self.set_output(output_item()).output['audible'])
                d = self.set_output(raw)
                self.assertIsNone(d.output)
                self.assertIsNone(d.output_view())
                # Le haut-parleur lui-même reste utilisable (droits, chemin) : seule la sortie
                # est inconnue.
                self.assertEqual((d.path_talk, d.state), (TALK, 'idle'))

    def test_offline_and_error_force_not_audible(self):
        for state in ('offline', 'error'):
            with self.subTest(state=state):
                d = self.set_output(output_item(), state=state, connected=state != 'offline',
                                    error_detail='ALSA en échec')
                # Dernière valeur connue gardée pour l'affichage, mais jamais audible.
                self.assertEqual(d.output, {**STORED, 'audible': False})
                self.assertFalse(d.output_view()['audible'])

    def test_unknown_state_forces_not_audible(self):
        d = self.set_output(output_item(), state='bizarre')
        self.assertEqual(d.state, '')
        self.assertFalse(d.output['audible'])

    def test_talking_keeps_audible(self):
        self.assertTrue(self.set_output(output_item(), state='talking').output['audible'])

    def test_never_measured_is_not_audible(self):
        d = self.set_output(output_item(checked_at=None))
        self.assertEqual(d.output, {**STORED, 'checked_at': None, 'audible': False})

    def test_view_rechecks_state(self):
        """Ligne en base incohérente (état changé sans resynchronisation) : la vue refuse aussi."""
        d = self.set_output(output_item())
        Device.objects.filter(slug=HP).update(state='offline')
        d.refresh_from_db()
        self.assertTrue(d.output['audible'])
        self.assertFalse(d.output_view()['audible'])

    def test_output_follows_each_sync(self):
        self.set_output(output_item())
        d = self.set_output(output_item(plugged=False, audible=False,
                                        checked_at='2026-11-26T10:00:02Z'))
        self.assertEqual((d.output['plugged'], d.output['audible'], d.output['checked_at']),
                         (False, False, '2026-11-26T10:00:02Z'))
        self.assertIsNone(self.set_output().output)

    def test_webcam_never_has_output(self):
        cam = device_item('usb-32e4-9230-p3-7')
        cam['output'] = output_item()
        self.plug(cam)
        inventory.invalidate()
        self.admin_list()
        d = Device.objects.get(slug='usb-32e4-9230-p3-7')
        self.assertIsNone(d.output)
        self.assertIsNone(d.output_view())


# ── Rendu au frontend ────────────────────────────────────────────────────────

class OutputApiTests(OutputCase):
    def test_member_device_list_carries_output(self):
        self.speak_grant()
        self.set_output(output_item())
        it = self.client.get('/api/devices/', **self.member).json()[0]
        self.assertEqual(it['output'], STORED)
        self.set_output()
        self.assertIsNone(self.client.get('/api/devices/', **self.member).json()[0]['output'])

    def test_webcam_output_null(self):
        self.grant(CAM)
        it = next(x for x in self.client.get('/api/devices/', **self.member).json()
                  if x['slug'] == CAM)
        self.assertIsNone(it['output'])

    def test_admin_list_carries_output(self):
        self.set_output(output_item(), state='error', error_detail='ALSA en échec')
        item = next(x for x in self.admin_list().json()['items'] if x['id'] == HP)
        self.assertEqual(item['output'], {**STORED, 'audible': False})
        cam = next(x for x in self.admin_list().json()['items'] if x['id'] == CAM)
        self.assertIsNone(cam['output'])

    def test_no_setting_route(self):
        """Affichage seul : `output` ne s'écrit par aucune route (PATCH l'ignore)."""
        self.set_output(output_item(audible=False))
        r = self.patch_device(HP, {'output': output_item()})
        self.assertIn(r.status_code, (200, 400, 409))
        self.assertFalse(Device.objects.get(slug=HP).output['audible'])
        self.assertFalse([c for c in self.device_calls() if c[0] == 'PATCH'])


# ── I4 v3 — pont ─────────────────────────────────────────────────────────────

class OutputBridgeTests(OutputCase):
    def test_output_copied_in_contract_order(self):
        self.speak_grant(email=MODEL)
        raw = output_item()
        raw.update(pcm='plughw:CARD=PCH,DEV=0', card='PCH', mixer={'card': 'PCH'})
        self.set_output(raw)
        sp = self.ask().json()['speakers'][0]
        self.assertEqual(list(sp), ['id', 'label', 'connected', 'state', 'output', 'loop',
                                    'paths'])
        self.assertEqual(sp['output'], STORED)
        self.assertEqual(sp['paths'], {'talk': TALK})

    def test_bridge_without_output_omits_key(self):
        """Sortie inconnue (lab-media v1, objet mal formé) : clé absente ⇒ B affiche
        « état inconnu » et désactive « Parler » (§9.6)."""
        self.speak_grant(email=MODEL)
        for raw in (..., output_item(audible='oui')):
            with self.subTest(raw=raw):
                self.set_output(raw)
                sp = self.ask().json()['speakers'][0]
                self.assertNotIn('output', sp)
                self.assertEqual(list(sp), ['id', 'label', 'connected', 'state', 'loop', 'paths'])

    def test_bridge_offline_and_error_not_audible_and_no_host_detail(self):
        self.speak_grant(email=MODEL)
        for state in ('offline', 'error'):
            with self.subTest(state=state):
                raw = output_item()
                raw['pcm'] = 'plughw:CARD=PCH,DEV=0'
                self.set_output(raw, state=state, connected=state != 'offline',
                                error_detail='aplay: plughw:CARD=PCH,DEV=0 en échec')
                body = self.ask().content.decode()
                self.assertNotIn('plughw', body)
                self.assertNotIn('PCH', body)
                self.assertNotIn('error_detail', body)
                sp = self.ask().json()['speakers'][0]
                self.assertEqual(sp['output'], {**STORED, 'audible': False})


# ── Le hook ne consulte jamais `audible` (§9.8) ──────────────────────────────

class HookIgnoresAudibleTests(OutputCase):
    def test_publish_allowed_whatever_the_output(self):
        self.speak_grant()
        cases = [..., output_item(audible=False, plugged=False), output_item(audible='?')]
        for i, raw in enumerate(cases):
            with self.subTest(raw=raw):
                self.set_output(raw)
                self.assertEqual(self.publish(sid=f'p{i}'), 200)

    def test_audible_output_does_not_open_without_right(self):
        self.set_output(output_item())
        self.assertNotEqual(self.publish(), 200)

    def test_ticket_publish_allowed_when_not_audible(self):
        self.speak_grant(email=MODEL)
        self.set_output(output_item(audible=False, plugged=False))
        ticket = self.ask().json()['ticket']
        self.assertEqual(self.publish(token=ticket, sid='t1'), 200)

    def test_inventory_never_called_by_hook(self):
        self.speak_grant()
        self.set_output(output_item())
        self.fake.calls.clear()
        self.publish(sid='p9')
        self.assertFalse(self.device_calls())


# Garde-fou : le faux lab-media par défaut reste un lab-media v1 (sans `output`), ce dont
# dépendent les tests du contrat v1 (formes exactes du pont).
assert 'output' not in speaker_item()
