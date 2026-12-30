/**
 * DANGER : l'essai de cette app parle au VRAI lab-media (caméras, micro, haut-parleur en service).
 * `proteger(page)` est à appeler en tête de CHAQUE test : il bloque dans le navigateur tout flux et toute
 * écriture, sauf les deux dont le backend ne fait rien d'autre qu'écrire dans la base de l'essai :
 *   PATCH /api/admin/devices/<id>/ avec le seul champ `label` ; POST /api/grants/ pour un compte inexistant.
 * Ne pas élargir sans avoir relu backend/api/views.py : `record`, l'oubli, la coupure, les boucles et le
 * retrait d'un droit agissent sur le matériel.
 */
import { expect, type Page } from '@playwright/test';

/** Domaine réservé (RFC 2606) : aucun compte du lab ne peut le porter. */
export const DOMAINE_ABSENT = '@absent.invalid';

function permise(methode: string, chemin: string, corps: unknown): boolean {
  if (!corps || typeof corps !== 'object') return false;
  if (methode === 'PATCH' && /^api\/admin\/devices\/[^/]+\/$/.test(chemin)) return Object.keys(corps).join() === 'label';
  if (methode === 'POST' && chemin === 'api/grants/') return String((corps as { email?: unknown }).email).endsWith(DOMAINE_ABSENT);
  return false;
}

export async function proteger(page: Page): Promise<{ ecritures: string[]; verifier: () => void }> {
  const api = process.env.ESSAI_API_URL ?? '';
  const ecritures: string[] = [];
  const bloquees: string[] = [];
  await page.route((url) => url.href.startsWith(api) || url.pathname.startsWith('/lab-media'), async (route) => {
    const requete = route.request();
    const methode = requete.method();
    const adresse = requete.url();
    if (adresse.startsWith(api)) {
      if (methode === 'GET') return route.continue();
      let corps: unknown = null;
      try { corps = requete.postDataJSON(); } catch { /* corps illisible : bloqué ci-dessous */ }
      if (permise(methode, adresse.slice(api.length), corps)) {
        ecritures.push(`${methode} ${adresse.slice(api.length)}`);
        return route.continue();
      }
    }
    bloquees.push(`${methode} ${adresse}`);
    return route.abort();
  });
  return { ecritures, verifier: () => expect(bloquees, 'gestes bloqués : ils auraient atteint le vrai matériel').toEqual([]) };
}
