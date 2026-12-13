// staging-auth.js
/*
Pinned, CI-identity-only onboarding for staging browser tests.
Version: 1.0.116
Implemented in: 0.261.401
Modern interface terms pages added in: 1.0.116
*/

import { createHash } from 'node:crypto';

// The terms pages a signed-in browser can be sent to. The server renders /terms-of-use with the
// classic or the Modern template, depending on the interface the user is on; the Modern
// interface's own app shows it at /v2/terms-of-use. The accept button's text is an admin
// setting, so the Modern app's button is found by its test id rather than by its words.
const TERMS_PAGES = {
    '/terms-of-use': {
        message: (page) => page.locator('.terms-message, .ms-terms-message'),
        accept: (page) => page.getByRole('button', { name: 'Accept and continue', exact: true }),
    },
    '/v2/terms-of-use': {
        message: (page) => page.getByTestId('v2-terms-of-use-message'),
        accept: (page) => page.getByTestId('v2-terms-accept'),
    },
};

export function isStagingTermsPath(pathname) {
    return Object.hasOwn(TERMS_PAGES, pathname);
}

function stagingOrigin(baseUrl) {
    const target = new URL(baseUrl);
    if (!['https:', 'http:'].includes(target.protocol) || target.username || target.password) {
        throw new Error('Terms onboarding requires a valid HTTP(S) origin without credentials.');
    }
    return target.origin;
}

export async function prepareStagingBrowser(context, baseUrl) {
    await context.addInitScript((origin) => {
        if (window.location.origin === origin) {
            window.localStorage.setItem('chatTutorialDismissed', 'dismissed');
        }
    }, stagingOrigin(baseUrl));
}

export async function completeStagingTermsOnboarding(page, { baseUrl, accessToken = '', termsSha256 = '' }) {
    const current = new URL(page.url());
    if (!isStagingTermsPath(current.pathname)) {
        return false;
    }
    const termsPage = TERMS_PAGES[current.pathname];

    const targetOrigin = stagingOrigin(baseUrl);
    if (current.origin !== targetOrigin) {
        throw new Error('Terms onboarding must remain on the configured staging origin.');
    }
    if (!accessToken) {
        throw new Error('Automatic terms onboarding is limited to the dedicated CI bearer identity.');
    }

    const expectedHash = termsSha256.trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(expectedHash)) {
        throw new Error('The CI identity needs a reviewed SIMPLECHAT_UI_TERMS_SHA256 before onboarding.');
    }

    const message = termsPage.message(page);
    await message.waitFor({ state: 'visible', timeout: 30000 });
    const text = (await message.innerText()).replace(/[ \t\r\n\f\v]+/g, ' ').replace(/^ +| +$/g, '');
    const actualHash = createHash('sha256').update(text, 'utf8').digest('hex');
    if (actualHash !== expectedHash) {
        throw new Error('Staging terms changed; review and pin their content before CI accepts them.');
    }
    const activeContentCount = await message.locator('a,script,iframe,form').count();
    if (activeContentCount) {
        throw new Error('Terms with links or active content require manual review.');
    }

    await termsPage.accept(page).click();
    await page.waitForURL((value) => !isStagingTermsPath(value.pathname), { timeout: 30000 });
    if (new URL(page.url()).origin !== targetOrigin) {
        throw new Error('Terms onboarding returned outside the configured staging origin.');
    }
    return true;
}
