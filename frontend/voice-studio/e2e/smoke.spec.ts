import { test, expect } from '@playwright/test';
test('real API and Russian shell', async ({page}) => {
  await page.goto('/');
  await expect(page.getByRole('heading', {name:'Студия сценариев'})).toBeVisible();
  await expect(page.getByRole('status')).toHaveText('Сервер доступен');
  expect(await page.locator('html').getAttribute('lang')).toBe('ru');
  const response = await page.request.get('/studio/api/v1/me');
  expect(response.status()).toBe(401);
});
