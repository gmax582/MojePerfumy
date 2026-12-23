// ==UserScript==
// @name         MojePerfumy — Auto-Sync Fragrantica
// @namespace    https://mojeperfumy.local/
// @version      1.0.1
// @description  Wysyła wyrenderowaną stronę zapachu z Fragrantica.pl / Fragrantica.com do lokalnej aplikacji MojePerfumy i obsługuje bezpieczny Auto-Sync w przeglądarce.
// @author       MojePerfumy
// @match        https://www.fragrantica.pl/perfumy/*
// @match        https://fragrantica.pl/perfumy/*
// @match        https://www.fragrantica.com/perfume/*
// @match        https://fragrantica.com/perfume/*
// @match        https://www.fragrantica.pl/szukaj/*
// @match        https://fragrantica.pl/szukaj/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_deleteValue
// @connect      127.0.0.1
// @run-at       document-idle
// ==/UserScript==

(function () {
    "use strict";

    const BRIDGE_BASE = "http://127.0.0.1:47621";
    const SYNC_STORAGE_KEY = "mp_fragrantica_sync_ctx_v1";
    const SYNC_TTL_MS = 15 * 60 * 1000;
    const DEFAULT_BRIDGE_TIMEOUT_MS = 12000;
    const ALLOWED_HOSTS = new Set(["fragrantica.pl", "www.fragrantica.pl", "fragrantica.com", "www.fragrantica.com"]);

    const EXTRA_FLANKER_TOKENS = new Set([
        "elixir", "extrait", "intense", "intensely", "extreme", "absolu", "absolut", "absolute",
        "bourbon", "zanzibar", "qahwa", "noir", "black", "white", "blanc", "gold", "blue", "bleu",
        "red", "rouge", "green", "pink", "rose", "oud", "sport", "fraiche", "fresh", "ice", "aqua",
        "summer", "winter", "night", "nuit", "midnight", "prive", "reserve", "royal", "platinum",
        "velvet", "amber", "vanilla", "vanille", "tobacco", "leather", "cherry", "honey", "coffee",
        "profumo", "profondo", "ultra", "cologne", "homme", "femme", "man", "men", "woman", "women",
    ]);

    const CONC_EXPAND_MAP = {
        edp: ["eau", "de", "parfum"],
        edt: ["eau", "de", "toilette"],
        edc: ["eau", "de", "cologne"],
        ext: ["extrait"],
        extract: ["extrait"],
    };

    const SEARCH_FILLER_TOKENS = new Set(["perfumes", "perfume", "fragrances", "fragrance", "cosmetics"]);

    function isSafeFragranticaUrl(rawUrl) {
        try {
            const u = new URL(rawUrl, window.location.origin);
            return u.protocol === "https:" && ALLOWED_HOSTS.has(u.hostname.toLowerCase());
        } catch (_e) {
            return false;
        }
    }

    function parseSyncParams() {
        const rawHash = (window.location.hash || "").replace(/^#/, "");
        const params = new URLSearchParams(rawHash);
        const token = (params.get("mp_token") || "").trim();
        const active = params.get("mp_sync") === "1" && Boolean(token);
        const id = parseInt(params.get("mp_id") || "0", 10) || 0;
        const query = (params.get("mp_q") || "").trim();
        return { active, id, token, query };
    }

    // === BEGIN SHARED: bridge_common ===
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
    // === END SHARED: bridge_common ===

    function createBanner(syncCtx, onManualSend) {
        const box = document.createElement("div");
        box.id = "mp-fragrantica-banner";
        Object.assign(box.style, {
            position: "fixed",
            bottom: "18px",
            right: "18px",
            zIndex: "999999",
            background: "#181C27",
            color: "#F1F5F9",
            border: "1px solid #334155",
            borderRadius: "12px",
            padding: "10px 14px",
            fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
            fontSize: "13px",
            boxShadow: "0 10px 28px rgba(0,0,0,0.45)",
            maxWidth: "380px",
            display: "flex",
            flexDirection: "column",
            gap: "8px",
        });

        const statusEl = document.createElement("div");
        statusEl.textContent = "🌸 MojePerfumy Auto-Sync Fragrantica";
        statusEl.style.fontWeight = "600";
        box.appendChild(statusEl);

        const btnRow = document.createElement("div");
        btnRow.style.display = "flex";
        btnRow.style.gap = "6px";
        btnRow.style.flexWrap = "wrap";

        const makeBtn = (label, bg, onClick) => {
            const b = document.createElement("button");
            b.type = "button";
            b.textContent = label;
            Object.assign(b.style, {
                background: bg,
                color: "#FFFFFF",
                border: "none",
                borderRadius: "8px",
                padding: "5px 10px",
                cursor: "pointer",
                fontSize: "12px",
                fontWeight: "600",
            });
            b.addEventListener("click", onClick);
            return b;
        };

        let stopped = false;
        const api = {
            onSkip: null,
            isStopped: () => stopped,
            setStatus: (msg, tone = "info") => {
                statusEl.textContent = msg;
                statusEl.style.color =
                    tone === "ok" ? "#4ADE80" : tone === "warn" ? "#FBBF24" : tone === "error" ? "#F87171" : "#F1F5F9";
            },
            hideControls: () => {
                btnRow.style.display = "none";
            },
        };

        if (onManualSend) {
            btnRow.appendChild(makeBtn("Wyślij teraz", "#C89D54", () => onManualSend()));
        }
        btnRow.appendChild(
            makeBtn("Pomiń", "#475569", () => {
                if (typeof api.onSkip === "function") api.onSkip();
            })
        );
        btnRow.appendChild(
            makeBtn("Zatrzymaj", "#B91C1C", async () => {
                stopped = true;
                clearSyncHash();
                clearSyncContext();
                api.hideControls();
                api.setStatus("⏹ Zatrzymano kolejkę Auto-Sync.", "warn");
                try {
                    await bridgePost("/api/fragrantica/stop", { mp_token: syncCtx.token });
                } catch (_e) {}
            })
        );

        box.appendChild(btnRow);
        document.body.appendChild(box);
        return api;
    }

    function normalizeSearchTokens(s, expandConc = false) {
        const raw = String(s || "")
            .replace(/[łŁ]/g, "l")
            .normalize("NFD")
            .replace(/[\u0300-\u036f]/g, "")
            .toLowerCase()
            .replace(/[^a-z0-9]+/g, " ")
            .trim()
            .split(/\s+/)
            .filter((t) => t.length >= 2 && !SEARCH_FILLER_TOKENS.has(t));
        if (!expandConc) return raw;
        const expanded = [];
        for (const tok of raw) {
            if (CONC_EXPAND_MAP[tok]) {
                expanded.push(...CONC_EXPAND_MAP[tok]);
            } else {
                expanded.push(tok);
            }
        }
        return expanded;
    }

    function pickBestSearchResult(query) {
        const qTokens = normalizeSearchTokens(query, true);
        const qSet = new Set(qTokens);
        const candidates = new Map();

        const links = document.querySelectorAll('a[href*="/perfumy/"], a[href*="/perfume/"]');
        links.forEach((a) => {
            const href = a.href ? a.href.split(/[?#]/)[0] : "";
            if (!href || !isSafeFragranticaUrl(href)) return;
            if (!/\/(?:perfumy|perfume)\/[^/]+\/[^/]+-\d+\.html$/i.test(href)) return;

            let urlObj;
            try {
                urlObj = new URL(href);
            } catch (_e) {
                return;
            }
            const parts = urlObj.pathname.split("/").filter(Boolean);
            if (parts.length < 3) return;
            let segBrand = parts[parts.length - 2] || "";
            let segName = (parts[parts.length - 1] || "").replace(/-\d+\.html$/i, "");
            try {
                segBrand = decodeURIComponent(segBrand);
            } catch (_e) {}
            try {
                segName = decodeURIComponent(segName);
            } catch (_e) {}
            const brandSet = new Set(normalizeSearchTokens(segBrand.replace(/[_-]+/g, " ")));
            const nameSet = new Set(normalizeSearchTokens(segName.replace(/[_-]+/g, " "), true));
            const linkText = (a.textContent || "").replace(/\s+/g, " ").trim();
            const candTokens = new Set(normalizeSearchTokens(`${segBrand} ${segName} ${linkText}`.replace(/[_-]+/g, " "), true));

            let score = 0;
            if (qSet.size === 0) {
                score = 1;
            } else {
                const nonBrandQ = [...qSet].filter((qt) => !brandSet.has(qt));
                if (nonBrandQ.length > 0 && !nonBrandQ.some((qt) => nameSet.has(qt))) return;
                let hits = 0;
                for (const qt of qSet) {
                    if (candTokens.has(qt)) hits++;
                }
                const recall = hits / qSet.size;
                const precision = candTokens.size > 0 ? hits / candTokens.size : 0;
                score = recall * 0.65 + precision * 0.35;
                if (qSet.size >= 2 && hits < 2) score *= 0.25;
                for (const ct of candTokens) {
                    if (!qSet.has(ct) && EXTRA_FLANKER_TOKENS.has(ct)) score -= 0.25;
                }
                if (hits === qSet.size && candTokens.size === qSet.size) score += 0.2;
            }
            const prev = candidates.get(href);
            if (!prev || score > prev.score) {
                candidates.set(href, { href, score });
            }
        });

        let best = null;
        for (const cand of candidates.values()) {
            if (!best || cand.score > best.score) best = cand;
        }
        return best && best.score >= 0.45 ? best.href : null;
    }

    let activeInFlight = false;

    function _jsonByteSize(str) {
        const serialized = JSON.stringify(str);
        if (typeof TextEncoder === "function") {
            return new TextEncoder().encode(serialized).length;
        }
        return serialized.length * 2;
    }

    function getCompactPageHtml() {
        const maxJsonBytes = 1950000;
        const raw = document.documentElement.outerHTML;
        if (_jsonByteSize(raw) <= maxJsonBytes) return raw;
        const clone = document.documentElement.cloneNode(true);
        clone.querySelectorAll("script, style, noscript, svg").forEach((el) => el.remove());
        let compact = clone.outerHTML;
        if (_jsonByteSize(compact) > maxJsonBytes) {
            clone.querySelectorAll(".review, .reviews, [data-review], .comment, .comments").forEach((el) => el.remove());
            compact = clone.outerHTML;
        }
        return compact;
    }

    async function sleepInterruptible(totalMs, banner) {
        const step = 250;
        let left = totalMs;
        while (left > 0) {
            if (banner.isStopped()) return false;
            const chunk = Math.min(step, left);
            await sleep(chunk);
            left -= chunk;
        }
        return !banner.isStopped();
    }

    async function advanceAfterResponse(resp, banner) {
        if (!resp || !resp.sync_active || !resp.next_url) {
            clearSyncHash();
            clearSyncContext();
            banner.hideControls();
            banner.setStatus(`✓ Zakończono Auto-Sync Fragrantica (${resp?.done || 0}/${resp?.total || 0}).`, "ok");
            return;
        }
        if (!isSafeFragranticaUrl(resp.next_url)) {
            clearSyncContext();
            banner.setStatus("⚠ Niebezpieczny kolejny adres URL — zatrzymano.", "error");
            return;
        }
        const waitMs = Math.max(1500, Number(resp.delay_ms) || 5000);
        const sec = Math.max(1, Math.round(waitMs / 1000));
        const actionTxt = resp.skipped ? "⏭ Pominięto" : "✓ Zapisano";
        banner.setStatus(
            `${actionTxt} (${resp.done}/${resp.total}). Następny za ${sec}s: ${resp.next_name || "..."}`,
            resp.skipped ? "warn" : "ok"
        );
        const cont = await sleepInterruptible(waitMs, banner);
        if (!cont) return;
        window.location.href = resp.next_url;
    }

    async function runSearchAutoSync(syncCtx) {
        saveSyncContext(syncCtx);
        clearSyncHash();
        const banner = createBanner(syncCtx, null);
        banner.setStatus(`🔎 Szukam „${syncCtx.query || "zapach"}” na Fragrantica.pl...`);

        banner.onSkip = async () => {
            if (activeInFlight) return;
            activeInFlight = true;
            banner.setStatus("⏭ Pomijam pozycję...", "warn");
            try {
                const resp = await bridgePost("/api/fragrantica/skip", {
                    mp_id: syncCtx.id,
                    mp_token: syncCtx.token,
                });
                await advanceAfterResponse(resp, banner);
            } catch (err) {
                if (err && err.status === 403) clearSyncContext();
                banner.setStatus(`⚠ Błąd połączenia: ${err.message}`, "error");
            } finally {
                activeInFlight = false;
            }
        };

        // Jeśli pole wyszukiwania na /szukaj/ jest puste, wpisz frazę ręcznie
        await sleep(700);
        if (banner.isStopped()) return;
        const pageTitle = (document.title || "").toLowerCase();
        if (/just a moment|attention required|verify you are human|too many requests|access denied|\b429\b/.test(pageTitle)) {
            banner.setStatus("⏸ Wyszukiwarka wymaga uwagi (limit 429 lub weryfikacja) — odczekaj i odśwież stronę.", "warn");
            return;
        }
        const input = document.querySelector('input[type="search"], input[placeholder*="Szukaj"], input.ais-SearchBox-input');
        if (input && syncCtx.query && !input.value.trim()) {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
            if (setter) setter.call(input, syncCtx.query);
            else input.value = syncCtx.query;
            input.dispatchEvent(new Event("input", { bubbles: true }));
        }

        // Poczekaj aż InstantSearch wyrenderuje wyniki (do ~5 s)
        let bestHref = null;
        for (let i = 0; i < 10; i++) {
            await sleep(500);
            if (banner.isStopped()) return;
            bestHref = pickBestSearchResult(syncCtx.query);
            if (bestHref) break;
        }

        if (bestHref && isSafeFragranticaUrl(bestHref)) {
            banner.setStatus("✓ Znaleziono stronę zapachu — przechodzę...", "ok");
            await sleep(700);
            if (banner.isStopped()) return;
            const frag = `mp_sync=1&mp_id=${syncCtx.id}&mp_token=${encodeURIComponent(syncCtx.token)}`;
            window.location.href = `${bestHref}#${frag}`;
        } else {
            banner.setStatus("⚠ Brak dopasowania na Fragrantica.pl — pomijam...", "warn");
            await sleep(900);
            if (!banner.isStopped() && typeof banner.onSkip === "function") {
                await banner.onSkip();
            }
        }
    }

    function looksLikeValidFragranticaPerfumePage() {
        const title = (document.title || "").toLowerCase();
        if (/just a moment|attention required|verify you are human|too many requests|access denied|\berror\s*429\b|\b429\b|\b404\b|not found|nie znaleziono/.test(title)) {
            return false;
        }
        const bodyText = (document.body?.innerText || "").slice(0, 600).toLowerCase();
        if (/too many requests|error\s*429|http\s*429|rate limit|verify you are human|just a moment/.test(bodyText)) {
            return false;
        }
        return Boolean(document.querySelector('h1[itemprop="name"], #pyramid, .accord-bar, [itemprop="ratingValue"]'));
    }

    async function sendCurrentPage(syncCtx, banner) {
        if (activeInFlight) return;
        if (!looksLikeValidFragranticaPerfumePage()) {
            banner.setStatus(
                "⏸ Strona Fragrantica wymaga uwagi (limit 429, brak danych lub weryfikacja). Odczekaj chwilę i odśwież albo kliknij „Wyślij teraz”.",
                "warn"
            );
            return;
        }
        activeInFlight = true;
        banner.setStatus("📤 Wysyłam dane strony do MojePerfumy...");
        try {
            const resp = await bridgePost("/api/fragrantica", {
                moje_perfumy_fragrantica: true,
                fragrantica_url: window.location.href.split("#")[0],
                html: getCompactPageHtml(),
                mp_id: syncCtx?.id || 0,
                mp_token: syncCtx?.token || "",
            });
            await advanceAfterResponse(resp, banner);
        } catch (err) {
            if (err && err.status === 403) {
                clearSyncContext();
            }
            banner.setStatus(`⚠ Błąd wysyłania: ${err.message}`, "error");
        } finally {
            activeInFlight = false;
        }
    }

    function mountManualButton() {
        if (document.getElementById("mp-fragrantica-manual-btn")) return;
        const btn = document.createElement("button");
        btn.id = "mp-fragrantica-manual-btn";
        btn.type = "button";
        btn.textContent = "🌸 Wyślij do MojePerfumy";
        btn.title = "Wyślij kartę zapachu do MojePerfumy (Alt+M)";
        Object.assign(btn.style, {
            position: "fixed",
            bottom: "18px",
            right: "18px",
            zIndex: "999998",
            background: "#C89D54",
            color: "#11151F",
            border: "none",
            borderRadius: "10px",
            padding: "8px 14px",
            fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
            fontSize: "13px",
            fontWeight: "700",
            cursor: "pointer",
            boxShadow: "0 8px 22px rgba(0,0,0,0.35)",
        });
        async function triggerManualSend() {
            if (btn.disabled) return;
            if (!looksLikeValidFragranticaPerfumePage()) {
                btn.textContent = "⚠ Brak danych zapachu";
                btn.title = "Strona nie wygląda na kompletną kartę zapachu Fragrantica.";
                btn.style.background = "#F87171";
                setTimeout(() => {
                    btn.textContent = "🌸 Wyślij do MojePerfumy";
                    btn.title = "Wyślij kartę zapachu do MojePerfumy (Alt+M)";
                    btn.style.background = "#C89D54";
                }, 3200);
                return;
            }
            btn.disabled = true;
            btn.textContent = "⏳ Wysyłam...";
            let resetMs = 2500;
            try {
                await bridgePost("/api/fragrantica", {
                    moje_perfumy_fragrantica: true,
                    fragrantica_url: window.location.href.split("#")[0],
                    html: getCompactPageHtml(),
                    mp_id: 0,
                    mp_token: "",
                });
                btn.textContent = "✓ Wysłano do MojePerfumy";
                btn.title = "Wyślij kartę zapachu do MojePerfumy (Alt+M)";
                btn.style.background = "#4ADE80";
            } catch (err) {
                const msg = String((err && err.message) || "Błąd połączenia");
                btn.textContent = msg.length > 42 ? `⚠ ${msg.slice(0, 41)}…` : `⚠ ${msg}`;
                btn.title = msg;
                btn.style.background = "#F87171";
                resetMs = 4500;
            } finally {
                setTimeout(() => {
                    btn.disabled = false;
                    btn.textContent = "🌸 Wyślij do MojePerfumy";
                    btn.style.background = "#C89D54";
                }, resetMs);
            }
        }
        btn.addEventListener("click", triggerManualSend);
        document.addEventListener("keydown", (ev) => {
            if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
            if (String(ev.key || "").toLowerCase() !== "m") return;
            const target = ev.target;
            if (
                target &&
                (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
            ) {
                return;
            }
            ev.preventDefault();
            triggerManualSend();
        });
        document.body.appendChild(btn);
    }

    // Punkt wejścia
    let sync = parseSyncParams();
    if (!sync.active) {
        const restored = loadSyncContext();
        if (restored && restored.active) sync = restored;
    } else {
        saveSyncContext(sync);
        clearSyncHash();
    }

    const isSearchPage = /\/szukaj\/?$/i.test(window.location.pathname);
    if (isSearchPage) {
        if (sync.active) {
            runSearchAutoSync(sync);
        }
        return;
    }

    const isPerfumePage = /\/(?:perfumy|perfume)\/[^/]+\/[^/]+-\d+\.html$/i.test(window.location.pathname);
    if (!isPerfumePage) return;

    if (!sync.active) {
        mountManualButton();
        return;
    }

    const banner = createBanner(sync, () => sendCurrentPage(sync, banner));
    banner.onSkip = async () => {
        if (activeInFlight) return;
        activeInFlight = true;
        banner.setStatus("⏭ Pomijam pozycję...", "warn");
        try {
            const resp = await bridgePost("/api/fragrantica/skip", {
                mp_id: sync.id,
                mp_token: sync.token,
            });
            await advanceAfterResponse(resp, banner);
        } catch (err) {
            if (isAuthExpiredError(err)) {
                clearSyncHash();
                clearSyncContext();
                banner.hideControls();
            }
            banner.setStatus(`⚠ Błąd połączenia: ${err.message}`, "error");
        } finally {
            activeInFlight = false;
        }
    };

    (async () => {
        await sleep(600);
        if (banner.isStopped()) return;
        await sendCurrentPage(sync, banner);
    })();
})();
