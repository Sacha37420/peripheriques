/**
 * Lecture de l'état d'une boucle imposée (contrat haut-parleur v3, §10.8) — affichage seul.
 * Rien n'est recalculé : état et compteur viennent de lab-media.
 */
import { SpeakerLoop } from './models';

export type LoopTone = 'live' | 'pause' | 'done' | 'error';

/** « joué 1 fois » / « joué 3 fois ». */
function played(n: number): string {
  return `joué ${n} fois`;
}

/**
 * Libellé de l'état : « En cours · joué N fois / sur M » (ou « · sans fin »),
 * « En pause (parole en cours) », « Terminé », « Erreur ».
 */
export function loopLabel(loop: SpeakerLoop): string {
  const total = loop.repetitions == null ? ' · sans fin' : ` / sur ${loop.repetitions}`;
  switch (loop.state) {
    case 'pending':
    case 'playing':
      return `En cours · ${played(loop.play_count)}${total}`;
    case 'suspended':
      return `En pause (parole en cours) · ${played(loop.play_count)}${total}`;
    case 'finished':
      return `Terminé · ${played(loop.play_count)}`;
    case 'stopped':
      return `Terminé (arrêt demandé) · ${played(loop.play_count)}`;
    case 'error':
      return 'Erreur';
  }
}

export function loopTone(loop: SpeakerLoop): LoopTone {
  switch (loop.state) {
    case 'pending':
    case 'playing':
      return 'live';
    case 'suspended':
      return 'pause';
    case 'error':
      return 'error';
    default:
      return 'done';
  }
}
