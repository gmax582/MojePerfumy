    function sleep(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    function clearSyncHash() {
        try {
            if (window.location.hash && window.location.hash.includes("mp_sync")) {
                history.replaceState(null, "", window.location.pathname + window.location.search);
            }
        } catch (_e) {
            // ignoruj ograniczenia historii
        }
    }

    function isAuthExpiredError(err) {
        return Boolean(err && err.status === 403);
    }

    const _TAB_NAME_PREFIX = "mp_sync_tab:";
    const _GM_REDIRECT_TTL_MS = 25 * 1000;

    function _ensureSyncTabMarker() {
        try {
            if (typeof window.name === "string" && window.name.startsWith(_TAB_NAME_PREFIX)) {
                return window.name;
            }
            const marker = `${_TAB_NAME_PREFIX}${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
            window.name = marker;
            return marker;
        } catch (_e) {
            return "";
        }
    }

    function _clearSyncTabMarker() {
        try {
            if (typeof window.name === "string" && window.name.startsWith(_TAB_NAME_PREFIX)) {
                window.name = "";
            }
        } catch (_e) {
            // ignoruj
        }
    }

    function saveSyncContext(ctx) {
        const tabId = _ensureSyncTabMarker();
        const payload = { ...ctx, savedAt: Date.now(), tabId };
        const raw = JSON.stringify(payload);
        // Główny stan trzymamy per-karta (sessionStorage), żeby inna otwarta karta nie przejęła kolejki
        try {
            sessionStorage.setItem(SYNC_STORAGE_KEY, raw);
        } catch (_e) {
            // ignoruj brak dostępu do sessionStorage
        }
        // Krótkotrwały (25 s) fallback w GM_setValue wyłącznie na przekierowanie domenowe (np. .com -> .de)
        try {
            if (typeof GM_setValue === "function") {
                GM_setValue(SYNC_STORAGE_KEY, raw);
            }
        } catch (_e) {
            // ignoruj
        }
    }

    function _isValidSyncRecord(parsed, maxTtlMs) {
        if (!parsed || !parsed.active || !parsed.token) return false;
        if (typeof parsed.savedAt !== "number" || !Number.isFinite(parsed.savedAt)) return false;
        const age = Date.now() - parsed.savedAt;
        return age >= 0 && age <= maxTtlMs;
    }

    function loadSyncContext() {
        try {
            const rawSess = sessionStorage.getItem(SYNC_STORAGE_KEY);
            if (rawSess) {
                const parsed = JSON.parse(rawSess);
                if (_isValidSyncRecord(parsed, SYNC_TTL_MS)) {
                    return parsed;
                }
                clearSyncContext();
                return null;
            }
        } catch (_e) {
            // spróbuj fallbacku GM poniżej
        }
        try {
            const tabId =
                typeof window.name === "string" && window.name.startsWith(_TAB_NAME_PREFIX) ? window.name : "";
            const rawGm = typeof GM_getValue === "function" ? GM_getValue(SYNC_STORAGE_KEY, "") : "";
            if (!rawGm) return null;
            const parsed = JSON.parse(rawGm);
            if (!_isValidSyncRecord(parsed, _GM_REDIRECT_TTL_MS)) {
                clearSyncContext();
                return null;
            }
            // Akceptuj fallback GM wyłącznie dla tej samej karty (przekierowanie zachowuje window.name)
            if (parsed.tabId && tabId !== parsed.tabId) {
                return null;
            }
            return parsed;
        } catch (_e) {
            clearSyncContext();
            return null;
        }
    }

    function clearSyncContext() {
        try {
            sessionStorage.removeItem(SYNC_STORAGE_KEY);
        } catch (_e) {
            // ignoruj
        }
        try {
            if (typeof GM_deleteValue === "function") {
                GM_deleteValue(SYNC_STORAGE_KEY);
            }
        } catch (_e) {
            // ignoruj
        }
        _clearSyncTabMarker();
    }

    function bridgePost(path, bodyObj, timeoutMs = DEFAULT_BRIDGE_TIMEOUT_MS) {
        const url = `${BRIDGE_BASE}${path}`;
        const bodyStr = JSON.stringify(bodyObj);

        if (typeof GM_xmlhttpRequest === "function") {
            return new Promise((resolve, reject) => {
                GM_xmlhttpRequest({
                    method: "POST",
                    url,
                    headers: { "Content-Type": "application/json" },
                    data: bodyStr,
                    timeout: timeoutMs,
                    onload: (res) => {
                        let parsed = {};
                        try {
                            parsed = JSON.parse(res.responseText || "{}");
                        } catch (_e) {}
                        if (res.status >= 200 && res.status < 300) {
                            resolve(parsed);
                        } else {
                            const err = new Error(parsed.error || `HTTP ${res.status}`);
                            err.status = res.status;
                            reject(err);
                        }
                    },
                    onerror: () => reject(new Error("Brak połączenia z lokalną aplikacją MojePerfumy")),
                    ontimeout: () => reject(new Error("Przekroczono czas odpowiedzi MojePerfumy")),
                    onabort: () => reject(new Error("Żądanie zostało przerwane")),
                });
            });
        }

        const ctrl = typeof AbortController === "function" ? new AbortController() : null;
        const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
        return fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: bodyStr,
            signal: ctrl ? ctrl.signal : undefined,
        })
            .then(async (r) => {
                const data = await r.json().catch(() => ({}));
                if (!r.ok) {
                    const err = new Error(data.error || `HTTP ${r.status}`);
                    err.status = r.status;
                    throw err;
                }
                return data;
            })
            .catch((err) => {
                if (err && err.name === "AbortError") {
                    throw new Error("Przekroczono czas odpowiedzi MojePerfumy");
                }
                if (err && typeof err.status === "number") {
                    throw err;
                }
                throw new Error("Brak połączenia z lokalną aplikacją MojePerfumy");
            })
            .finally(() => {
                if (timer) clearTimeout(timer);
            });
    }
