// admin_live_dictation_test.js
// "Test live dictation" on the classic admin page (Voice section).
//
// The check itself lives in the V2 build (lib/liveDictationProbe.ts, the same one the V2 admin
// pane uses) and reaches this page through the classic live dictation module that base.html
// points at (window.simplechatLiveDictationUrl). It opens a WebSocket from this browser to
// SimpleChat the way users' dictation does and reports Connected, Blocked or Not configured.

(function () {
    const RESULT_CLASSES = {
        connected: 'alert-success',
        blocked: 'alert-danger',
        not_configured: 'alert-warning',
        error: 'alert-danger',
    };

    function loadProbe() {
        const url = window.simplechatLiveDictationUrl;
        if (!url) {
            return Promise.resolve(null);
        }
        return import(url)
            .then(() => window.SimpleChatLiveDictation || null)
            .catch(() => null);
    }

    function showResult(container, result, steps) {
        container.classList.remove('d-none', 'alert-success', 'alert-danger', 'alert-warning');
        container.classList.add(RESULT_CLASSES[result.outcome] || 'alert-danger');
        container.dataset.probeOutcome = result.outcome;
        container.replaceChildren();

        const message = document.createElement('div');
        message.textContent = result.message;
        container.appendChild(message);

        if (result.outcome === 'blocked' && steps.length) {
            const list = document.createElement('ol');
            list.className = 'mb-0 mt-2 small';
            steps.forEach((step) => {
                const item = document.createElement('li');
                item.textContent = step;
                list.appendChild(item);
            });
            container.appendChild(list);
        }
    }

    function initLiveDictationTest() {
        const button = document.getElementById('live_dictation_test_btn');
        const container = document.getElementById('live_dictation_test_result');
        if (!button || !container) {
            return;
        }
        const label = button.querySelector('span');

        button.addEventListener('click', async () => {
            button.disabled = true;
            if (label) {
                label.textContent = 'Testing…';
            }
            try {
                if (window.simplechatLiveDictationUrl === null) {
                    // The server found no V2 build, which carries live dictation.
                    showResult(container, {
                        outcome: 'not_configured',
                        message: 'This deployment was built without the V2 UI, which provides live dictation. Voice input records and uploads instead.',
                    }, []);
                    return;
                }
                const api = await loadProbe();
                if (!api || typeof api.probe !== 'function') {
                    showResult(container, {
                        outcome: 'error',
                        message: 'The test could not load. Reload the page and try again.',
                    }, []);
                    return;
                }
                const result = await api.probe();
                showResult(container, result, api.probeBlockedSteps || []);
            } finally {
                button.disabled = false;
                if (label) {
                    label.textContent = 'Test again';
                }
            }
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initLiveDictationTest);
    } else {
        initLiveDictationTest();
    }
})();
