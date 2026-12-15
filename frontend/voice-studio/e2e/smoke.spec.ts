import { test, expect } from '@playwright/test';
test('real API and Russian shell', async ({page}) => {
  await page.goto('/');
  await expect(page.getByRole('heading', {name:'Вход в приложение'})).toBeVisible();
  expect(await page.locator('html').getAttribute('lang')).toBe('ru');
  expect((await page.request.get('/studio/api/v1/health')).status()).toBe(200);
  expect((await page.request.get('/studio/api/v1/me')).status()).toBe(401);
});
