/**
 * Lecture de l'état de sortie d'un haut-parleur (contrat haut-parleur v2, §9.7) — affichage
 * seul. Rien n'est recalculé : `audible` vient de lab-media ; ces fonctions ne font que dire
 * POURQUOI la sortie n'est pas audible, pour le texte visible et l'infobulle du bouton
 * « Parler ».
 */
import { DeviceState, SpeakerOutput } from './models';

/** Au-delà, l'âge de la mesure est affiché (§9.7). */
export const OUTPUT_STALE_MS = 10_000;

export type PlugLabel = 'Branché' | 'Débranché' | 'Inconnu';

export function plugLabel(out: SpeakerOutput | null): PlugLabel {
  if (out?.plugged === true) return 'Branché';
  if (out?.plugged === false) return 'Débranché';
  return 'Inconnu';
}

/** « 80 % », ou « inconnu ». Arrondi à l'unité pour l'affichage seulement. */
export function volumeLabel(out: SpeakerOutput | null): string {
  return out?.volume_pct == null ? 'inconnu' : `${Math.round(out.volume_pct)} %`;
}

/**
 * Raison pour laquelle on ne peut pas parler, ou null si la sortie est audible.
 * `ready` : le lecteur du haut-parleur est prêt (inventaire : connecté, idle/talking).
 */
export function talkBlockReason(out: SpeakerOutput | null, ready: boolean,
                                state: DeviceState): string | null {
  if (!ready || state === 'offline' || state === 'error') {
    return 'Haut-parleur indisponible pour le moment (lecteur hors ligne ou en erreur).';
  }
  if (!out) return 'État inconnu : la sortie du haut-parleur n’a pas pu être lue.';
  if (out.audible === true) return null;
  if (out.plugged === false) return 'Prise débranchée : rien n’est branché sur la sortie du haut-parleur.';
  if (out.muted === true) return 'Sortie coupée sur l’ordinateur.';
  if (out.auto_muted_by) return `Sortie coupée par une autre prise : ${out.auto_muted_by}.`;
  if (out.volume_pct != null && out.volume_pct < out.min_volume_pct) {
    return `Volume sous le seuil : ${volumeLabel(out)} (minimum ${Math.round(out.min_volume_pct)} %).`;
  }
  if (out.plugged == null || out.muted == null || out.volume_pct == null || !out.checked_at) {
    return 'État inconnu : la sortie du haut-parleur n’a pas pu être lue entièrement.';
  }
  return 'Le serveur média n’annonce pas le haut-parleur comme audible.';
}

/** « mesuré il y a 35 s » si la mesure a plus de 10 s ; null sinon (ou sans date). */
export function measureAge(out: SpeakerOutput | null, now: number): string | null {
  if (!out?.checked_at) return null;
  const at = Date.parse(out.checked_at);
  if (!Number.isFinite(at)) return null;
  const ms = now - at;
  if (ms <= OUTPUT_STALE_MS) return null;
  const s = Math.round(ms / 1000);
  if (s < 120) return `mesuré il y a ${s} s`;
  const min = Math.round(s / 60);
  if (min < 120) return `mesuré il y a ${min} min`;
  const h = Math.round(min / 60);
  if (h < 48) return `mesuré il y a ${h} h`;
  return `mesuré il y a ${Math.round(h / 24)} jours`;
}
