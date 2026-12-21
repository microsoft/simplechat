// public_directory_save_probe.js
// Runs the real classic public directory script against a small jQuery stand-in and
// prints, as JSON, the settings requests it makes for one scenario.
// Usage: node public_directory_save_probe.js <public_directory.js> <scenario.json>
// Version: 1.0.182
// Implemented in: 1.0.182

const fs = require('fs');
const vm = require('vm');

const [scriptPath, scenarioPath] = process.argv.slice(2);
const scenario = JSON.parse(fs.readFileSync(scenarioPath, 'utf8'));

const posts = [];
const toasts = [];
const navigations = [];
const handlers = {};
let readyCallback = null;
let storedSettings = JSON.parse(JSON.stringify(scenario.storedSettings));
let postStatuses = (scenario.postStatuses || []).slice();

function deferred(result, ok = true) {
    const callbacks = { done: [], fail: [], always: [] };
    const self = {
        done(fn) { callbacks.done.push(fn); return self; },
        fail(fn) { callbacks.fail.push(fn); return self; },
        always(fn) { callbacks.always.push(fn); return self; },
    };
    setTimeout(() => {
        (ok ? callbacks.done : callbacks.fail).forEach(fn => fn(result));
        callbacks.always.forEach(fn => fn(result));
    }, 0);
    return self;
}

// Every element is the same chainable stand-in; only what the scenario needs is real.
function element(selector) {
    const self = new Proxy({}, {
        get(_target, prop) {
            if (prop === '__probeElement') return true;
            if (prop === 'on') {
                return (eventName, childOrFn, maybeFn) => {
                    const key = typeof childOrFn === 'string' ? `${selector} ${childOrFn}` : selector;
                    handlers[`${eventName}:${key}`] = typeof childOrFn === 'function' ? childOrFn : maybeFn;
                    return self;
                };
            }
            if (prop === 'val') return () => (selector === '#directory-page-size-select' ? '10' : '');
            if (prop === 'hasClass') {
                return name => selector === 'clicked' && name === 'visible' && scenario.clickedVisible === true;
            }
            if (prop === 'data') return () => scenario.clickedWorkspaceId;
            if (prop === 'is') return () => false;
            if (prop === 'each') return () => self;
            if (prop === 'length') return 0;
            return () => self;
        },
    });
    return self;
}

function $(target) {
    if (target && target.nodeType === 9) {
        return { ready(fn) { readyCallback = fn; } };
    }
    if (target && target.__probeElement) {
        return target;
    }
    return element(typeof target === 'string' ? target : 'element');
}
$.get = function (url) {
    if (url === '/api/user/settings') {
        return deferred({ settings: JSON.parse(JSON.stringify(storedSettings)) });
    }
    if (url.startsWith('/api/public_workspaces/discover')) {
        return deferred(scenario.workspaces);
    }
    return deferred({});
};
$.ajax = function (options) {
    const body = JSON.parse(options.data);
    posts.push(body);
    const status = postStatuses.length ? postStatuses.shift() : 200;
    setTimeout(() => {
        if (status === 200) {
            Object.assign(storedSettings, body.settings);
            options.success && options.success({});
        } else {
            options.error && options.error({ status, responseJSON: { error: 'Rejected by the test' } });
        }
    }, 0);
};

const domNode = () => ({ appendChild() {}, append() {}, setAttribute() {}, className: '', colSpan: 0 });
const context = {
    $,
    jQuery: $,
    console: { log() {}, warn() {}, error() {} },
    setTimeout,
    Promise,
    JSON,
    Object,
    Array,
    Math,
    parseInt,
    encodeURIComponent,
    confirm: () => true,
    bootstrap: { Modal: function () {} },
    showToast: (message, variant) => toasts.push({ message, variant }),
    document: {
        nodeType: 9,
        getElementById: () => ({}),
        createElement: domNode,
        createTextNode: () => ({}),
    },
    window: { location: {} },
};
Object.defineProperty(context.window.location, 'href', {
    set(value) { navigations.push(value); },
});
vm.createContext(context);
vm.runInContext(fs.readFileSync(scriptPath, 'utf8'), context, { filename: scriptPath });

const settle = () => new Promise(resolve => setTimeout(resolve, 20));

(async () => {
    readyCallback();
    await settle();
    posts.length = 0;
    const handler = handlers[scenario.event];
    if (!handler) {
        throw new Error(`No handler for ${scenario.event}`);
    }
    handler.call(element('clicked'));
    await settle();
    process.stdout.write(JSON.stringify({ posts, toasts, navigations, storedSettings }));
})().catch(error => {
    process.stderr.write(String(error && error.stack || error));
    process.exit(1);
});
