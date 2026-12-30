import { test, expect } from '@playwright/test';
import { ouvrir, surveiller, unique } from './outils';
import { proteger } from './garde';

test('un administrateur renomme un périphérique : le nom est gardé et repris dans les droits', async ({ page }) => {
  const garde = await proteger(page);
  const bilan = surveiller(page);
  const inventaire = page.waitForResponse((r) => r.url().endsWith('/api/admin/devices/'));
  await ouvrir(page, 'peripheriques');
  const [appareil, voisin]: { id: string; label: string }[] = (await (await inventaire).json()).items;
  expect(voisin, 'deux périphériques connus au moins').toBeDefined();
  const nouveau = unique('Parcours');

  const carte = page.locator(`article[data-id="${appareil.id}"]`);
  const nom = carte.getByLabel('Nom d’affichage');
  const renommer = carte.getByRole('button', { name: 'Renommer' });
  await expect(nom).toHaveValue(appareil.label);
  await expect(renommer).toBeDisabled();

  await nom.fill('   ');
  await expect(carte.getByText('Le nom ne peut pas être vide.')).toBeVisible();
  await expect(renommer).toBeDisabled();
  await nom.fill(voisin.label.toUpperCase());
  await expect(carte.getByText('Ce nom est déjà porté par un autre périphérique.')).toBeVisible();
  await expect(renommer).toBeDisabled();
  expect(garde.ecritures).toEqual([]);

  await nom.fill(nouveau);
  await renommer.click();
  await expect(carte.getByText('Nom enregistré.')).toBeVisible();
  await page.reload();
  await expect(carte.getByRole('heading', { name: nouveau, exact: true })).toBeVisible();
  await page.locator('nav.nav').getByTitle('Droits', { exact: true }).click();
  await expect(page.locator(`#grant-device option[value="${appareil.id}"]`)).toContainText(nouveau);

  // Le nom d'origine est de nouveau libre : on le rend.
  await page.locator('nav.nav').getByTitle('Périphériques', { exact: true }).click();
  await nom.fill(appareil.label);
  await renommer.click();
  await expect(carte.getByRole('heading', { name: appareil.label, exact: true })).toBeVisible();
  garde.verifier();
  bilan.verifier();
});

test('le catalogue dit quel matériel acheter, et lequel éviter pour un enregistrement continu', async ({ page }) => {
  const garde = await proteger(page);
  const bilan = surveiller(page);
  const recu = page.waitForResponse((r) => r.url().endsWith('/api/admin/materiel/'));
  await ouvrir(page, 'materiel');
  const catalogue: { items: { name: string; verdict: string }[] } = await (await recu).json();
  const fiches = page.locator('article.item');
  await expect(fiches).toHaveCount(catalogue.items.length);
  const conseilles = catalogue.items.filter((i) => i.verdict === 'recommandé').length;
  expect(conseilles).toBeGreaterThan(0);
  await expect(page.locator('.badge-green', { hasText: 'recommandé' })).toHaveCount(conseilles);

  const fiche = (nom: string) => fiches.filter({ has: page.getByRole('heading', { name: nom, exact: true }) });
  const bonne = fiche('Tapo C210 (2K)');
  await expect(bonne).toContainText('Enregistrement continu 24/7 : oui');
  await expect(bonne).toContainText('Sans batterie');
  const achat = bonne.locator('a.btn').first();
  await expect(achat).toHaveAttribute('href', /^https:\/\//);
  await expect(achat).toHaveAttribute('rel', /noopener/);
  const source = bonne.locator('details a').first();
  await expect(source).toBeHidden();
  await bonne.getByText(/^Sources \(\d+\)$/).click();
  await expect(source).toBeVisible();

  const mauvaise = fiche('Tapo C420 (kit 2 caméras + hub H100)');
  await expect(mauvaise).toContainText('déconseillé pour ce service');
  await expect(mauvaise).toContainText(/Enregistrement continu 24\/7 : non(?! confirmé)/);
  expect(garde.ecritures).toEqual([]);
  garde.verifier();
  bilan.verifier();
});
