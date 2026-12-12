import { Component, Input } from '@angular/core';
import { SpeakerOutput } from '../../core/models';
import { measureAge, plugLabel, volumeLabel } from '../../core/speaker-output';

/**
 * État réel de la sortie d'un haut-parleur (contrat haut-parleur v2, §9.7) : prise, volume,
 * coupure, coupure par une autre prise, âge de la mesure. Affichage seul — aucun réglage.
 * Tout texte venu de l'API (nom de prise) est rendu par interpolation.
 */
@Component({
  selector: 'app-speaker-output',
  standalone: true,
  template: `
    <ul class="out" data-test="speaker-output" aria-label="État de la sortie du haut-parleur">
      <li data-test="output-plug">Prise : <strong>{{ plug() }}</strong></li>
      <li data-test="output-volume">Volume : <strong>{{ volume() }}</strong></li>
      @if (output?.muted === true) { <li class="warn" data-test="output-muted">coupé</li> }
      @if (output?.auto_muted_by) {
        <li class="warn" data-test="output-auto-muted">coupé par {{ output!.auto_muted_by }}</li>
      }
      @if (age(); as a) { <li class="mute" data-test="output-age">{{ a }}</li> }
    </ul>
  `,
  styles: [`
    .out { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); list-style: none;
           margin: 0; padding: 0; font-size: var(--text-sm); color: var(--text-mute); }
    .out strong { color: var(--text); font-weight: 600; }
    .out .warn { color: var(--text); font-weight: 600; }
    .out .mute { font-style: italic; }
  `],
})
export class SpeakerOutputComponent {
  /** null = état inconnu (lab-media d'avant la v2, ou sortie illisible). */
  @Input() output: SpeakerOutput | null = null;
  /** Instant courant (ms), fourni par la page pour que l'âge avance sans relire l'API. */
  @Input() now = Date.now();

  plug(): string { return plugLabel(this.output); }
  volume(): string { return volumeLabel(this.output); }
  age(): string | null { return measureAge(this.output, this.now); }
}
