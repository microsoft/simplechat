// staging-chat-smoke.spec.js
/*
UI smoke test for staging chat deployment.
Version: 1.0.116
Implemented in: 0.241.017; 0.241.018
Modern interface in: 1.0.116

This test signs in as the CI identity, accepts the pinned Terms of Use if they are shown,
starts a new chat in the Modern interface (the default since 1.0), sends a prompt and waits
for the real model to return a unique marker. The default command uses runner-local
Chromium; the separate Azure command retains optional Playwright Workspaces execution.
*/

import { existsSync } from 'node:fs';
import { randomUUID } from 'node:crypto';

import { expect, test } from '@playwright/test';

import { completeStagingTermsOnboarding, isStagingTermsPath, prepareStagingBrowser } from './staging-auth.js';

const baseUrl = (process.env.SIMPLECHAT_UI_BASE_URL ?? '').replace(/\/$/, '');
const storageState = process.env.SIMPLECHAT_UI_STORAGE_STATE
    || process.env.SIMPLECHAT_UI_ADMIN_STORAGE_STATE
    || '';
const accessToken = process.env.SIMPLECHAT_UI_ACCESS_TOKEN || '';
const termsSha256 = process.env.SIMPLECHAT_UI_TERMS_SHA256 || '';
const customPrompt = process.env.SIMPLECHAT_UI_SMOKE_PROMPT || '';
const expectedResponse = customPrompt ? '' : `SIMPLECHAT_CI_${randomUUID().replaceAll('-', '')}`;
const smokePrompt = customPrompt || `CI smoke test. Reply with exactly this text: ${expectedResponse}`;
const responseTimeoutMs = Number(process.env.SIMPLECHAT_UI_SMOKE_RESPONSE_TIMEOUT_MS ?? 180000);
const chatPath = '/v2/chat';

test.skip(!baseUrl, 'Set SIMPLECHAT_UI_BASE_URL to run this staging UI smoke test.');
test.skip(!accessToken && (!storageState || !existsSync(storageState)), 'Set SIMPLECHAT_UI_ACCESS_TOKEN or a valid SIMPLECHAT_UI_STORAGE_STATE/SIMPLECHAT_UI_ADMIN_STORAGE_STATE file.');

if (accessToken) {
    test.use({ extraHTTPHeaders: { Authorization: `Bearer ${accessToken}` } });
}
else if (storageState) {
    test.use({ storageState });
}

test('staging chat can create conversation and receive response', async ({ page }) => {
    let conversationId = null;
    const composer = page.getByRole('textbox', { name: 'Message', exact: true });
    // The Modern app opens its terms page in the browser after it loads, so the test waits for
    // whichever comes first, the terms or the composer, instead of reading the address once.
    const termsText = page.locator('[data-testid="v2-terms-of-use-message"], .terms-message, .ms-terms-message');

    try {
        await prepareStagingBrowser(page.context(), baseUrl);
        if (accessToken) {
            const sessionResponse = await page.context().request.post(`${baseUrl}/ci-auth/session`, {
                headers: { Authorization: `Bearer ${accessToken}` },
                timeout: 30000,
            });
            expect(sessionResponse.ok(), `Expected CI bearer session setup to succeed, got HTTP ${sessionResponse.status()}.`).toBeTruthy();
        }

        const response = await page.goto(`${baseUrl}${chatPath}`, { waitUntil: 'load', timeout: 60000 });
        expect(response, `Expected a navigation response when loading ${chatPath}.`).not.toBeNull();
        expect([401, 403], 'Authenticated storage state was rejected by the staging chat page.').not.toContain(response.status());
        expect(response.ok(), `Expected ${chatPath} to load successfully, got HTTP ${response.status()}.`).toBeTruthy();

        await expect(composer.or(termsText).first()).toBeVisible({ timeout: 60000 });
        if (isStagingTermsPath(new URL(page.url()).pathname)) {
            await completeStagingTermsOnboarding(page, { baseUrl, accessToken, termsSha256 });
            if (new URL(page.url()).pathname !== chatPath) {
                await page.goto(`${baseUrl}${chatPath}`, { waitUntil: 'load', timeout: 60000 });
            }
        }
        await expect(composer).toBeVisible({ timeout: 30000 });

        // A chat page opened from elsewhere starts empty; New chat makes sure of it.
        const newChat = page.getByTitle('Start a new chat', { exact: true });
        if (await newChat.isVisible()) {
            await newChat.click();
        }

        await composer.fill(smokePrompt);
        await page.getByRole('button', { name: 'Send message', exact: true }).click();

        const messages = page.locator('[aria-label="Conversation messages"]');
        await expect(messages.getByText(smokePrompt, { exact: true })).toBeVisible({ timeout: 15000 });

        // The page writes the new conversation's id into the address bar once it exists.
        await page.waitForURL((value) => Boolean(value.searchParams.get('conversationId')), { timeout: 30000 });
        conversationId = new URL(page.url()).searchParams.get('conversationId');
        expect(conversationId, 'Expected the staging smoke test to create a conversation.').toBeTruthy();

        if (expectedResponse) {
            // The prompt holds the marker too, but only the reply is exactly the marker.
            await expect(messages.getByText(expectedResponse, { exact: true }).first())
                .toBeVisible({ timeout: responseTimeoutMs });
        }
        await expect(page.getByRole('button', { name: 'Stop generating', exact: true }))
            .toHaveCount(0, { timeout: responseTimeoutMs });
        await expect(messages.getByRole('alert')).toHaveCount(0);
    }
    finally {
        if (conversationId) {
            const cleanup = await page.context().request.delete(`${baseUrl}/api/conversations/${conversationId}`, { timeout: 30000 });
            expect(cleanup.ok() || cleanup.status() === 404, `CI conversation cleanup failed with HTTP ${cleanup.status()}.`).toBeTruthy();
        }
    }
});
