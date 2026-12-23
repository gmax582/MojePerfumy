// ==UserScript==
// @name         MojePerfumy — Auto-sync i wysyłanie danych z Parfumo
// @namespace    https://mojeperfumy.local/
// @version      2.2.0
// @description  Jednym kliknięciem (lub Alt+M) wysyła oceny, głosy, Masculine/Modern % i link bezpośrednio do aplikacji MojePerfumy (localhost) oraz obsługuje automatyczną synchronizację wsadową w 1 karcie przeglądarki.
// @author       MojePerfumy
// @match        https://www.parfumo.com/Perfumes/*
// @match        https://www.parfumo.com/*/Perfumes/*
// @match        https://www.parfumo.com/Parfums/*
// @match        https://www.parfumo.com/*/Parfums/*
// @match        https://parfumo.com/Perfumes/*
// @match        https://parfumo.com/*/Perfumes/*
// @match        https://parfumo.com/Parfums/*
// @match        https://parfumo.com/*/Parfums/*
// @match        https://www.parfumo.de/Parfums/*
// @match        https://www.parfumo.de/*/Parfums/*
// @match        https://www.parfumo.de/Perfumes/*
// @match        https://www.parfumo.de/*/Perfumes/*
// @match        https://parfumo.de/Parfums/*
// @match        https://parfumo.de/*/Parfums/*
// @match        https://parfumo.de/Perfumes/*
// @match        https://parfumo.de/*/Perfumes/*
// @match        https://www.parfumo.net/Perfumes/*
// @match        https://www.parfumo.net/*/Perfumes/*
// @match        https://www.parfumo.net/Parfums/*
// @match        https://www.parfumo.net/*/Parfums/*
// @match        https://parfumo.net/Perfumes/*
// @match        https://parfumo.net/*/Perfumes/*
// @match        https://parfumo.net/Parfums/*
// @match        https://parfumo.net/*/Parfums/*
// @match        https://www.parfumo.com/s_perfumes_x.php*
// @match        https://parfumo.com/s_perfumes_x.php*
// @match        https://www.parfumo.de/s_perfumes_x.php*
// @match        https://parfumo.de/s_perfumes_x.php*
// @match        https://www.parfumo.net/s_perfumes_x.php*
// @match        https://parfumo.net/s_perfumes_x.php*
// @grant        GM_setClipboard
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
    const SYNC_STORAGE_KEY = "mp_parfumo_sync_ctx";
    const SYNC_TTL_MS = 10 * 60 * 1000;
    const DEFAULT_BRIDGE_TIMEOUT_MS = 4500;
    const PARFUMO_HOST_RE = /(?:^|\.)parfumo\.(?:com|net|de)$/i;

    function isSafeParfumoUrl(rawUrl) {
        if (!rawUrl || typeof rawUrl !== "string") return false;
        try {
            const parsed = new URL(rawUrl, window.location.origin);
            return parsed.protocol === "https:" && PARFUMO_HOST_RE.test(parsed.hostname);
        } catch (_err) {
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
        const rawFb = (params.get("mp_fb") || "").trim();
        const fallbacks = rawFb ? rawFb.split("||").map((s) => s.trim()).filter(Boolean) : [];
        return { active, id, token, query, fallbacks };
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

    let sync = parseSyncParams();
    if (sync.active) {
        // Zapisz kontekst w sessionStorage karty na wypadek reloadu po Cloudflare Turnstile, po czym wyczyść hash URL
        saveSyncContext(sync);
        clearSyncHash();
    } else {
        const restored = loadSyncContext();
        if (restored && restored.active) {
            sync = restored;
        }
    }
    const isSearchPage = /\/s_perfumes_x\.php$/i.test(window.location.pathname);

    // Na stronie wyszukiwania aktywuj się WYŁĄCZNIE podczas aktywnej kolejki Auto-Sync (#mp_sync=1)
    if (isSearchPage) {
        if (!sync.active) {
            return;
        }
        runSearchAutoSync(sync);
        return;
    }

    // Pomiń strony list/kategorii/marek — zostaw tylko strony zapachów (/Perfumes/Marka/Zapach lub /pl/Perfumes/Marka/Zapach)
    const pathParts = window.location.pathname.split("/").filter(Boolean);
    const sectionIdx = pathParts.findIndex((p) => {
        const low = p.toLowerCase();
        return low === "perfumes" || low === "parfums";
    });
    if (sectionIdx === -1 || pathParts.length - sectionIdx < 3) {
        return;
    }

    const TYPE_MAP = {
        scent: ["parfumo_scent", "parfumo_scent_votes"],
        durability: ["parfumo_longevity", "parfumo_longevity_votes"],
        sillage: ["parfumo_sillage", "parfumo_sillage_votes"],
        bottle: ["parfumo_bottle", null],
        pricing: ["parfumo_value", null],
    };

    const MASC_LABELS = "Masculine|Maskulin|Męskie|Męski|Mężczyźni";
    const FEM_LABELS = "Feminine|Feminin|Damskie|Damski|Kobiety";
    const MOD_LABELS = "Modern|Nowoczesne|Nowoczesny|Współczesne|Współczesny";
    const CLASSIC_LABELS = "Classic|Klassisch|Klasyczne|Klasyczny";
    const ALL_STYLE_LABELS = `(?:${MASC_LABELS}|${FEM_LABELS}|${MOD_LABELS}|${CLASSIC_LABELS})`;
    const NEXT_LABEL_RE = new RegExp(
        `^[\\s|•·,;/–—-]+${ALL_STYLE_LABELS}(?![A-Za-zÀ-ž\\u0100-\\u017F])(?!\\s*:?\\s*\\d{1,3}\\s*%)`,
        "i"
    );
    const PREV_LABEL_RE = new RegExp(
        `(?:^|[\\s|•·,;(])(?:${ALL_STYLE_LABELS})(?:[ \\t]*:[ \\t]*|\\s+)$`,
        "i"
    );
    // Para "etykieta procent" w tej samej linii tuz za wartoscia (np. "Masculine 82% Feminine 18%")
    const AFTER_LABEL_PAIR_RE = new RegExp(`^[ \\t|]+(?:${ALL_STYLE_LABELS})[ \\t:]+\\d{1,3}\\s*%`, "i");

    // Procent po innej etykiecie (np. "Fall 38% 38%" - wykres Parfumo dubluje wartosci w SVG) nalezy do tamtej etykiety
    const PREV_VALUE_RE = /[^\W\d_]{2,}[ \t:]*\d{1,3}\s*%[\s|]*$/i;

    function buildStyleMatchers(labelsRegex) {
        return {
            after: new RegExp(
                `(?:^|[\\s|•·,;(])(?:${labelsRegex})(?:[ \\t]*:[ \\t]*|\\s+)(\\d{1,3})\\s*%`,
                "i"
            ),
            before: new RegExp(
                `(?:^|[\\s|•·,;(])(\\d{1,3})\\s*%\\s+(?:${labelsRegex})(?=$|[\\s|•·,;)])`,
                "i"
            ),
        };
    }

    const STYLE_MATCHERS = {
        masc: buildStyleMatchers(MASC_LABELS),
        fem: buildStyleMatchers(FEM_LABELS),
        mod: buildStyleMatchers(MOD_LABELS),
        classic: buildStyleMatchers(CLASSIC_LABELS),
    };

    const METRIC_KEYS = [
        "parfumo_scent",
        "parfumo_longevity",
        "parfumo_sillage",
        "parfumo_bottle",
        "parfumo_value",
        "parfumo_masculine",
        "parfumo_modern",
    ];

    const EXTRA_FLANKER_TOKENS = new Set([
        "elixir",
        "extrait",
        "intense",
        "intensely",
        "extreme",
        "absolu",
        "absolut",
        "absolute",
        "bourbon",
        "zanzibar",
        "qahwa",
        "noir",
        "black",
        "white",
        "blanc",
        "gold",
        "blue",
        "bleu",
        "red",
        "rouge",
        "sport",
        "fraiche",
        "fresh",
        "cologne",
        "parfum",
        "oud",
        "prive",
        "privee",
        "reserve",
        "royal",
        "profumo",
        "profondo",
        "summer",
        "night",
        "nuit",
    ]);

    let activeAutoSyncBanner = null;
    let activeAutoSyncCtx = null;
    let activeAutoSyncInFlight = false;

    function parseIntSafe(raw) {
        if (!raw) return 0;
        const digits = String(raw).replace(/[^\d]/g, "");
        return digits ? parseInt(digits, 10) : 0;
    }

    // Łączy rozdzielone białymi znakami ułamki (np. <span>7</span><span>.8</span> -> "7\n.8" -> "7.8")
    function joinSplitDecimals(str) {
        return String(str || "")
            .replace(/(\d)\s+([.,])\s*(\d)(?!\d)/g, "$1.$3")
            .replace(/(\d)([.,])\s+(\d)(?!\d)/g, "$1.$3");
    }

    const IGNORED_TEXT_CONTAINERS = ".review, .reviews, .comment, .comments, .statement, .statements, .modal";

    function readVisibleTextFast(root) {
        if (!root) return "";
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
            acceptNode: (node) => {
                const p = node.parentElement;
                if (!p) return NodeFilter.FILTER_REJECT;
                const tag = p.tagName;
                if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT" || tag === "TEMPLATE") {
                    return NodeFilter.FILTER_REJECT;
                }
                if (p.closest && p.closest(IGNORED_TEXT_CONTAINERS)) {
                    return NodeFilter.FILTER_REJECT;
                }
                return NodeFilter.FILTER_ACCEPT;
            },
        });
        const chunks = [];
        let cur;
        while ((cur = walker.nextNode()) !== null) {
            const val = (cur.nodeValue || "").trim();
            if (val) chunks.push(val);
        }
        return chunks.join(" ");
    }

    function getCombinedText(_fastMode = false) {
        const root = document.querySelector("main, #main, .p_details_holder") || document.body;
        const baseText = root ? readVisibleTextFast(root) : "";
        const parts = [baseText];
        const extraEls = document.querySelectorAll(
            'svg text, svg tspan, [class*="chart"] [title], [class*="chart"] [aria-label]'
        );
        if (extraEls.length > 0) {
            const buf = [];
            extraEls.forEach((el) => {
                const t = (el.textContent || "").trim();
                if (t) buf.push(t);
                const title = (el.getAttribute("title") || "").trim();
                if (title) buf.push(title);
                const aria = (el.getAttribute("aria-label") || "").trim();
                if (aria) buf.push(aria);
            });
            if (buf.length > 0) {
                parts.push(buf.join(" "));
            }
        }
        return parts.join("\n");
    }

    function extractPctWithMatcher(text, matcher) {
        const flagsAfter = matcher.after.flags.includes("g") ? matcher.after.flags : `${matcher.after.flags}g`;
        const flagsBefore = matcher.before.flags.includes("g") ? matcher.before.flags : `${matcher.before.flags}g`;
        const rxAfter = new RegExp(matcher.after.source, flagsAfter);
        const rxBefore = new RegExp(matcher.before.source, flagsBefore);

        let mAfter = null;
        let afterVal = null;
        let afterHasColon = false;
        let afterPair = false;
        let candAfter;
        while ((candAfter = rxAfter.exec(text)) !== null) {
            const afterEnd = candAfter.index + candAfter[0].length;
            const tail = text.slice(afterEnd, afterEnd + 48);
            if (!NEXT_LABEL_RE.test(tail)) {
                const val = parseFloat(candAfter[1]);
                if (val >= 0 && val <= 100) {
                    mAfter = candAfter;
                    afterVal = val;
                    afterHasColon = candAfter[0].includes(":");
                    afterPair = AFTER_LABEL_PAIR_RE.test(tail);
                    break;
                }
            }
        }

        let mBefore = null;
        let beforeVal = null;
        let beforeBelongsToPrev = false;
        let candBefore;
        while ((candBefore = rxBefore.exec(text)) !== null) {
            const val = parseFloat(candBefore[1]);
            if (val >= 0 && val <= 100) {
                const headStart = Math.max(0, candBefore.index - 32);
                const leadOffset = /^\s/.test(candBefore[0]) ? 1 : 0;
                const head = text.slice(headStart, candBefore.index + leadOffset);
                const belongsPrev = PREV_LABEL_RE.test(head) || PREV_VALUE_RE.test(head);
                if (!belongsPrev) {
                    mBefore = candBefore;
                    beforeVal = val;
                    beforeBelongsToPrev = false;
                    break;
                }
                if (beforeVal === null) {
                    mBefore = candBefore;
                    beforeVal = val;
                    beforeBelongsToPrev = true;
                }
            }
        }

        if (afterVal !== null && beforeVal !== null && mAfter && mBefore) {
            const beforeEnd = mBefore.index + mBefore[0].length;
            if (beforeEnd >= mAfter.index) {
                return afterHasColon || beforeBelongsToPrev || afterPair ? afterVal : beforeVal;
            }
            return mBefore.index < mAfter.index && !beforeBelongsToPrev ? beforeVal : afterVal;
        }
        if (afterVal !== null) return afterVal;
        if (beforeVal !== null) return beforeVal;
        return null;
    }

    function hasBothAudienceAndStyle(text) {
        const hasMasc =
            extractPctWithMatcher(text, STYLE_MATCHERS.masc) !== null ||
            extractPctWithMatcher(text, STYLE_MATCHERS.fem) !== null;
        const hasMod =
            extractPctWithMatcher(text, STYLE_MATCHERS.mod) !== null ||
            extractPctWithMatcher(text, STYLE_MATCHERS.classic) !== null;
        return hasMasc && hasMod;
    }

    function findAudienceHeading() {
        const candidates = document.querySelectorAll(
            "h1, h2, h3, h4, .headline, .section-title, [class*='audience'], [id*='audience'], [class*='chart']"
        );
        for (const el of candidates) {
            if (el.children.length > 3) continue;
            const t = (el.textContent || "").trim().toLowerCase();
            if (
                t === "audience & style" ||
                t === "audience" ||
                t === "zielgruppe & stil" ||
                t === "zielgruppe" ||
                t === "odbiorcy i styl" ||
                t === "grupa docelowa i styl" ||
                t === "odbiorcy" ||
                (t.length < 45 &&
                    (t.includes("audience") ||
                        t.includes("zielgruppe") ||
                        t.includes("odbiorc") ||
                        t.includes("grupa docelowa")))
            ) {
                return el;
            }
        }
        return null;
    }

    async function waitForAudience(maxChecks, intervalMs, shouldAbort) {
        for (let i = 0; i < maxChecks; i++) {
            if (shouldAbort()) return false;
            await sleep(intervalMs);
            if (shouldAbort()) return false;
            if (hasBothAudienceAndStyle(getCombinedText(true))) {
                return true;
            }
        }
        return false;
    }

    async function ensureAudienceLoaded(options = {}) {
        const { allowUserCancel = false, isAborted = null } = options;
        if (hasBothAudienceAndStyle(getCombinedText(true))) {
            return;
        }
        const origX = window.scrollX;
        const origY = window.scrollY;
        const deadline = Date.now() + 3600;
        let userInterrupted = false;

        const onUserScroll = () => {
            userInterrupted = true;
        };
        const shouldAbort = () =>
            Date.now() > deadline ||
            (allowUserCancel && userInterrupted) ||
            (typeof isAborted === "function" && isAborted());

        if (allowUserCancel) {
            window.addEventListener("wheel", onUserScroll, { passive: true, once: true });
            window.addEventListener("touchstart", onUserScroll, { passive: true, once: true });
        }

        try {
            const heading = findAudienceHeading();
            if (heading) {
                heading.scrollIntoView({ behavior: "instant", block: "center" });
                window.dispatchEvent(new Event("scroll"));
                if (await waitForAudience(8, 160, shouldAbort)) {
                    return;
                }
            }

            const step = Math.max(450, Math.round(window.innerHeight * 0.85));
            let y = step;
            let safetySteps = 0;
            while (safetySteps < 14 && !shouldAbort()) {
                safetySteps++;
                const maxScroll = Math.max(
                    document.body ? document.body.scrollHeight : 0,
                    document.documentElement ? document.documentElement.scrollHeight : 0
                );
                const targetY = Math.min(y, maxScroll);
                window.scrollTo({ top: targetY, behavior: "instant" });
                window.dispatchEvent(new Event("scroll"));

                const foundNow = !heading ? findAudienceHeading() : null;
                if (foundNow) {
                    foundNow.scrollIntoView({ behavior: "instant", block: "center" });
                    window.dispatchEvent(new Event("scroll"));
                    if (await waitForAudience(6, 150, shouldAbort)) {
                        return;
                    }
                    break;
                } else if (await waitForAudience(1, 110, shouldAbort)) {
                    return;
                }

                if (targetY >= maxScroll - window.innerHeight + 20) {
                    // Na samym dole bez nagłówka sekcji Audience nie marnuj dodatkowego oczekiwania
                    if (heading) {
                        await waitForAudience(2, 140, shouldAbort);
                    }
                    break;
                }
                y += step;
            }
        } finally {
            if (allowUserCancel) {
                window.removeEventListener("wheel", onUserScroll);
                window.removeEventListener("touchstart", onUserScroll);
            }
            if (!userInterrupted) {
                window.scrollTo({ left: origX, top: origY, behavior: "instant" });
            }
        }
    }

    function extractParfumoData() {
        const canonical = document.querySelector('link[rel="canonical"]');
        const rawUrl = (canonical && canonical.href) || window.location.href.split(/[?#]/)[0];
        const data = {
            moje_perfumy_parfumo: 1,
            parfumo_url: rawUrl,
        };

        const fromDomHasVotes = {};
        document.querySelectorAll(".rating-item[data-type]").forEach((box) => {
            if (box.closest(".review, .reviews, .comment, .comments, .statement, .statements, .modal, [id*='review']")) {
                return;
            }
            const dtype = (box.getAttribute("data-type") || "").trim().toLowerCase();
            if (!TYPE_MAP[dtype]) return;
            const [scoreKey, votesKey] = TYPE_MAP[dtype];
            const rawTxt = joinSplitDecimals(box.innerText || box.textContent || "");
            const txt = rawTxt.replace(/\s+/g, " ").trim();

            const mVotes = txt.match(
                /(?:^|\s)(\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b/i
            );
            const hasVotes = Boolean(mVotes);

            if (data[scoreKey] !== undefined && (fromDomHasVotes[scoreKey] || !hasVotes)) {
                return;
            }

            const cleaned = txt.replace(
                /(?:^|[\s(\[])(?:\d{1,3}(?:[.,\s\u00a0]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b|\b0\s+10\b/gi,
                " "
            );
            const mScore =
                cleaned.match(/\b(10(?:[.,]0)?|\d[.,]\d)\b/) || cleaned.match(/\b(10|\d)\b/);
            if (mScore) {
                const val = parseFloat(mScore[1].replace(",", "."));
                if (val >= 0 && val <= 10) {
                    data[scoreKey] = val;
                    fromDomHasVotes[scoreKey] = hasVotes;
                }
            }
            if (votesKey && mVotes) {
                data[votesKey] = parseIntSafe(mVotes[1]);
            }
        });

        const fullText = joinSplitDecimals(getCombinedText());
        const textSpecs = [
            ["parfumo_scent", "parfumo_scent_votes", "(?:Scent|Duft|Zapach)"],
            ["parfumo_longevity", "parfumo_longevity_votes", "(?:Longevity|Durability|Haltbarkeit|Trwałość)"],
            ["parfumo_sillage", "parfumo_sillage_votes", "(?:Sillage|Projekcja)"],
            ["parfumo_bottle", null, "(?:Bottle|Flakon|Butelka)"],
            [
                "parfumo_value",
                null,
                "(?:Value(?:\\s+for\\s+money)?|Pricing|Preis[\\s/\\-]+Leistung|Stosunek\\s+jakości\\s+do\\s+ceny|Cena\\s*(?:/|do)\\s*Jakość|Cena\\s+do\\s+jakości)",
            ],
        ];
        for (const [scoreKey, votesKey, labelRx] of textSpecs) {
            if (data[scoreKey] !== undefined) continue;
            const re = new RegExp(
                `(?:^|[\\s|•·,;(\\[])(?:${labelRx})(?:[ \\t]*:[ \\t]*|\\s+)(10(?:[.,]0)?|\\d[.,]\\d|\\d)(?=$|[\\s/|•·,;)\\]])`,
                "gi"
            );
            let bestVal = undefined;
            let bestIsDecimal = false;
            let m;
            while ((m = re.exec(fullText)) !== null) {
                const rawNum = m[1];
                const tail = fullText.slice(m.index + m[0].length, m.index + m[0].length + 80);
                if (rawNum === "0" && /^\s+10(?:\s|$)/.test(tail)) continue;
                // Odrzuć liczbę głosów stojącą zamiast oceny (np. "Scent 5 Ratings" bez średniej)
                if (/^\s*(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b/i.test(tail)) continue;
                const val = parseFloat(rawNum.replace(",", "."));
                if (val < 0 || val > 10) continue;
                const mVotes = tail.match(
                    /^\s*(?:\/\s*10\s*)?[(\[]?\s*(\d{1,3}(?:[.,\s]\d{3})+|\d+)\s+(?:Ratings?|Bewertungen?|Ocen[ay]?|Głos(?:y|ów)?)\b/i
                );
                if (mVotes) {
                    data[scoreKey] = val;
                    if (votesKey) data[votesKey] = parseIntSafe(mVotes[1]);
                    bestVal = val;
                    break;
                }
                const isDec = /[.,]/.test(rawNum);
                if (bestVal === undefined || (isDec && !bestIsDecimal)) {
                    bestVal = val;
                    bestIsDecimal = isDec;
                }
            }
            if (data[scoreKey] === undefined && bestVal !== undefined) {
                data[scoreKey] = bestVal;
            }
        }

        let masc = extractPctWithMatcher(fullText, STYLE_MATCHERS.masc);
        if (masc === null) {
            const fem = extractPctWithMatcher(fullText, STYLE_MATCHERS.fem);
            if (fem !== null) masc = Math.round((100 - fem) * 10) / 10;
        }
        if (masc !== null) {
            data.parfumo_masculine = Math.max(0, Math.min(100, masc));
        }

        let mod = extractPctWithMatcher(fullText, STYLE_MATCHERS.mod);
        if (mod === null) {
            const classic = extractPctWithMatcher(fullText, STYLE_MATCHERS.classic);
            if (classic !== null) mod = Math.round((100 - classic) * 10) / 10;
        }
        if (mod !== null) {
            data.parfumo_modern = Math.max(0, Math.min(100, mod));
        }

        return data;
    }

    function formatShortSummary(payload) {
        return [
            payload.parfumo_scent !== undefined ? `S:${payload.parfumo_scent}` : null,
            payload.parfumo_longevity !== undefined ? `L:${payload.parfumo_longevity}` : null,
            payload.parfumo_sillage !== undefined ? `Si:${payload.parfumo_sillage}` : null,
            payload.parfumo_bottle !== undefined ? `B:${payload.parfumo_bottle}` : null,
            payload.parfumo_value !== undefined ? `V:${payload.parfumo_value}` : null,
            payload.parfumo_masculine !== undefined ? `M:${Math.round(payload.parfumo_masculine)}%` : null,
            payload.parfumo_modern !== undefined ? `Mod:${Math.round(payload.parfumo_modern)}%` : null,
        ]
            .filter(Boolean)
            .join(" ");
    }

    async function copyToClipboard(str) {
        if (typeof GM_setClipboard === "function") {
            GM_setClipboard(str, "text");
            return;
        }
        if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(str);
            return;
        }
        const ta = document.createElement("textarea");
        ta.value = str;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
    }

    // ------------------------------------------------------------------
    // Panel statusu dla trybu Auto-Sync (wspólny dla stron zapachów i wyszukiwania)
    // ------------------------------------------------------------------
    function createSyncBanner(syncCtx) {
        let box = document.getElementById("mp-parfumo-sync-banner");
        if (box) box.remove();

        box = document.createElement("div");
        box.id = "mp-parfumo-sync-banner";
        Object.assign(box.style, {
            position: "fixed",
            right: "20px",
            bottom: "70px",
            zIndex: "2147483647",
            minWidth: "290px",
            maxWidth: "420px",
            padding: "12px 14px",
            borderRadius: "12px",
            border: "1px solid #D4AF37",
            background: "rgba(20, 22, 28, 0.96)",
            color: "#F5F2E8",
            fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
            fontSize: "12.5px",
            lineHeight: "1.4",
            boxShadow: "0 10px 28px rgba(0, 0, 0, 0.45)",
        });

        const titleRow = document.createElement("div");
        Object.assign(titleRow.style, {
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "8px",
            marginBottom: "6px",
        });

        const title = document.createElement("strong");
        title.textContent = "⚡ MojePerfumy Auto-Sync";
        title.style.color = "#F5E6B3";
        titleRow.appendChild(title);

        const btnWrap = document.createElement("div");
        Object.assign(btnWrap.style, { display: "flex", gap: "6px" });

        const btnSkip = document.createElement("button");
        btnSkip.type = "button";
        btnSkip.textContent = "⏭ Pomiń";
        Object.assign(btnSkip.style, {
            padding: "3px 8px",
            borderRadius: "6px",
            border: "1px solid #555A68",
            background: "#262A35",
            color: "#D8DCE6",
            fontSize: "11px",
            cursor: "pointer",
        });

        const btnStop = document.createElement("button");
        btnStop.type = "button";
        btnStop.textContent = "⏹ Zatrzymaj";
        Object.assign(btnStop.style, {
            padding: "3px 8px",
            borderRadius: "6px",
            border: "1px solid #C65B5B",
            background: "#3A1E22",
            color: "#FFD2D2",
            fontSize: "11px",
            fontWeight: "600",
            cursor: "pointer",
        });

        btnWrap.appendChild(btnSkip);
        btnWrap.appendChild(btnStop);
        titleRow.appendChild(btnWrap);

        const statusEl = document.createElement("div");
        statusEl.textContent = "Inicjalizacja...";
        statusEl.style.color = "#D5D9E2";

        box.appendChild(titleRow);
        box.appendChild(statusEl);
        document.body.appendChild(box);

        let stopped = false;

        const api = {
            isStopped: () => stopped,
            setStatus: (text, tone = "info") => {
                statusEl.textContent = text;
                if (tone === "ok") {
                    box.style.borderColor = "#4CAF50";
                    statusEl.style.color = "#A5F3B2";
                } else if (tone === "warn") {
                    box.style.borderColor = "#E6A23C";
                    statusEl.style.color = "#FFE0A3";
                } else if (tone === "error") {
                    box.style.borderColor = "#E57373";
                    statusEl.style.color = "#FFCDD2";
                } else {
                    box.style.borderColor = "#D4AF37";
                    statusEl.style.color = "#D5D9E2";
                }
            },
            hideControls: () => {
                btnSkip.style.display = "none";
                btnStop.style.display = "none";
            },
            setSkipEnabled: (enabled) => {
                btnSkip.disabled = !enabled;
                btnSkip.style.opacity = enabled ? "1" : "0.45";
                btnSkip.style.cursor = enabled ? "pointer" : "default";
            },
            onSkip: null,
        };

        btnStop.addEventListener("click", async () => {
            stopped = true;
            api.hideControls();
            clearSyncHash();
            clearSyncContext();
            api.setStatus("⏹ Zatrzymano Auto-Sync.", "warn");
            try {
                await bridgePost("/api/parfumo/stop", { mp_token: syncCtx.token });
            } catch (_err) {
                // brak połączenia nie blokuje zatrzymania po stronie karty
            }
        });

        btnSkip.addEventListener("click", async () => {
            if (typeof api.onSkip === "function") {
                api.onSkip();
            }
        });

        return api;
    }

    async function advanceAfterResponse(resp, banner) {
        if (banner.isStopped()) return;
        banner.setSkipEnabled(false);
        if (resp && resp.sync_active && resp.next_url) {
            if (!isSafeParfumoUrl(resp.next_url)) {
                banner.hideControls();
                clearSyncHash();
                clearSyncContext();
                banner.setStatus("⚠ Zablokowano niebezpieczny adres przekierowania z mostka.", "error");
                return;
            }
            const delayMs = Math.max(1200, Number(resp.delay_ms) || 2200);
            const secs = Math.max(1, Math.round(delayMs / 1000));
            const prefix = resp.skipped
                ? "⏭ Pominięto"
                : resp.has_metrics === false
                  ? "ℹ Brak ocen na stronie"
                  : "✓ Zapisano";
            const tone = resp.skipped || resp.has_metrics === false ? "warn" : "ok";
            banner.setStatus(
                `${prefix} (${resp.done}/${resp.total}) — za ${secs}s: ${resp.next_name || "następny zapach"}`,
                tone
            );
            const steps = Math.max(1, Math.ceil(delayMs / 250));
            for (let i = 0; i < steps; i++) {
                await sleep(250);
                if (banner.isStopped()) return;
            }
            window.location.href = resp.next_url;
        } else {
            banner.hideControls();
            clearSyncHash();
            clearSyncContext();
            const summary = resp && resp.total ? ` (${resp.done}/${resp.total})` : "";
            banner.setStatus(`✓ Zakończono Auto-Sync${summary}! Możesz zamknąć tę kartę.`, "ok");
        }
    }

    function createSkipHandler(syncCtx, banner, onStateChange = null) {
        let skipInFlight = false;
        const handler = async () => {
            if (banner.isStopped() || skipInFlight) return;
            skipInFlight = true;
            banner.setSkipEnabled(false);
            if (typeof onStateChange === "function") onStateChange(true);
            try {
                const resp = await bridgePost("/api/parfumo/skip", {
                    mp_id: syncCtx.id,
                    mp_token: syncCtx.token,
                });
                await advanceAfterResponse(resp, banner);
            } catch (err) {
                skipInFlight = false;
                if (isAuthExpiredError(err)) {
                    clearSyncHash();
                    clearSyncContext();
                    banner.hideControls();
                } else {
                    banner.setSkipEnabled(true);
                }
                if (typeof onStateChange === "function") onStateChange(false);
                banner.setStatus(`⚠ Brak połączenia z MojePerfumy: ${err.message}`, "error");
            }
        };
        handler.isInFlight = () => skipInFlight;
        return handler;
    }

    // ------------------------------------------------------------------
    // Auto-Sync na stronie wyszukiwania Parfumo (dla perfum bez zapisanego URL)
    // ------------------------------------------------------------------
    const CONC_EXPAND_MAP = {
        edp: ["eau", "de", "parfum"],
        edt: ["eau", "de", "toilette"],
        edc: ["eau", "de", "cologne"],
        ext: ["extrait"],
        extract: ["extrait"],
    };
    const SEARCH_FILLER_TOKENS = new Set(["perfumes", "perfume", "fragrances", "fragrance", "cosmetics"]);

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
        const skipSegments = ["/tops/", "/trends", "/dupes", "/new", "/all", "/brands/"];
        const qTokens = normalizeSearchTokens(query, true);
        const qSet = new Set(qTokens);
        const candidates = new Map();

        const searchScope =
            document.querySelector(".p-boxes, .search-results, #search_results, main, #main") || document;
        const links = searchScope.querySelectorAll('a[href*="/Perfumes/"], a[href*="/Parfums/"]');

        links.forEach((a) => {
            const href = a.href ? a.href.split(/[?#]/)[0] : "";
            if (!href || !isSafeParfumoUrl(href)) return;
            const low = href.toLowerCase();
            if (skipSegments.some((seg) => low.includes(seg))) return;
            let urlObj;
            try {
                urlObj = new URL(href);
            } catch (_e) {
                return;
            }
            const parts = urlObj.pathname.split("/").filter(Boolean);
            const idx = parts.findIndex((p) => p.toLowerCase() === "perfumes" || p.toLowerCase() === "parfums");
            if (idx === -1 || parts.length - idx !== 3) return;

            let segBrand = parts[idx + 1];
            let segName = parts[idx + 2];
            try {
                segBrand = decodeURIComponent(segBrand);
                segName = decodeURIComponent(segName);
            } catch (_e) {
                // zostaw surowy segment przy błędnym kodowaniu %
            }
            const brandTokenSet = new Set(normalizeSearchTokens(segBrand.replace(/[_-]+/g, " ")));
            const nameTokenSet = new Set(normalizeSearchTokens(segName.replace(/[_-]+/g, " "), true));
            const slugText = `${segBrand} ${segName}`.replace(/[_-]+/g, " ");
            const linkText = (a.textContent || "").replace(/\s+/g, " ").trim();
            const cardEl = a.closest(".col, .p-box");
            const concBadge = cardEl ? cardEl.querySelector(".label_a, .p_con") : null;
            const concText = concBadge ? (concBadge.textContent || "").replace(/\s+/g, " ").trim() : "";
            const candTokens = new Set(normalizeSearchTokens(`${slugText} ${linkText} ${concText}`, true));

            let score = 0;
            if (qTokens.length === 0) {
                score = 1;
            } else {
                // Ochrona przed trafieniem samej marki: wymaga trafienia co najmniej 1 tokenu zapytania w nazwie zapachu
                const nonBrandQ = [...qSet].filter((qt) => !brandTokenSet.has(qt));
                if (nonBrandQ.length > 0 && !nonBrandQ.some((qt) => nameTokenSet.has(qt))) {
                    return;
                }
                let hits = 0;
                for (const qt of qSet) {
                    if (candTokens.has(qt)) hits++;
                }
                const recall = hits / qSet.size;
                const precision = candTokens.size > 0 ? hits / candTokens.size : 0;
                score = recall * 0.65 + precision * 0.35;
                if (qSet.size >= 2 && hits < 2) {
                    score *= 0.25;
                }
                // Kara za nadmiarowe tokeny flankerów (np. "Dior Sauvage" nie wybiera "Sauvage Elixir")
                for (const ct of candTokens) {
                    if (!qSet.has(ct) && EXTRA_FLANKER_TOKENS.has(ct)) {
                        score -= 0.25;
                    }
                }
                if (hits === qSet.size && candTokens.size === qSet.size) {
                    score += 0.2;
                }
            }
            const prev = candidates.get(href);
            if (!prev || score > prev.score) {
                candidates.set(href, { href, score });
            }
        });

        let best = null;
        for (const cand of candidates.values()) {
            if (!best || cand.score > best.score) {
                best = cand;
            }
        }
        return best && best.score >= 0.45 ? best.href : null;
    }

    async function runSearchAutoSync(syncCtx) {
        const banner = createSyncBanner(syncCtx);
        banner.setStatus(`🔎 Szukam „${syncCtx.query || "zapach"}” na Parfumo...`);

        const doSkip = createSkipHandler(syncCtx, banner);
        banner.onSkip = doSkip;

        await sleep(600);
        if (banner.isStopped() || doSkip.isInFlight()) return;

        const bestHref = pickBestSearchResult(syncCtx.query);
        if (bestHref && isSafeParfumoUrl(bestHref)) {
            banner.setSkipEnabled(false);
            banner.setStatus("✓ Znaleziono stronę zapachu — przechodzę...", "ok");
            await sleep(750);
            if (banner.isStopped() || doSkip.isInFlight()) return;
            const frag = `mp_sync=1&mp_id=${syncCtx.id}&mp_token=${encodeURIComponent(syncCtx.token)}`;
            window.location.href = `${bestHref}#${frag}`;
        } else if (Array.isArray(syncCtx.fallbacks) && syncCtx.fallbacks.length > 0) {
            const [nextQuery, ...restFallbacks] = syncCtx.fallbacks;
            banner.setStatus(`🔎 Brak trafień — próbuję „${nextQuery}”...`);
            await sleep(650);
            if (banner.isStopped() || doSkip.isInFlight()) return;
            const nextQs = new URLSearchParams({ in: "1", filter: nextQuery }).toString();
            const fbPart = restFallbacks.length > 0 ? `&mp_fb=${encodeURIComponent(restFallbacks.join("||"))}` : "";
            const frag = `mp_sync=1&mp_id=${syncCtx.id}&mp_token=${encodeURIComponent(syncCtx.token)}&mp_q=${encodeURIComponent(syncCtx.query || "")}${fbPart}`;
            window.location.href = `${window.location.origin}/s_perfumes_x.php?${nextQs}#${frag}`;
        } else {
            banner.setStatus("⚠ Brak dopasowania w wyszukiwarce Parfumo — pomijam...", "warn");
            await sleep(900);
            await doSkip();
        }
    }

    // ------------------------------------------------------------------
    // Auto-Sync na stronie szczegółów zapachu
    // ------------------------------------------------------------------
    async function runDetailAutoSync(syncCtx) {
        const banner = createSyncBanner(syncCtx);
        activeAutoSyncBanner = banner;
        activeAutoSyncCtx = syncCtx;

        const doSkip = createSkipHandler(syncCtx, banner);
        banner.onSkip = doSkip;

        // Sprawdź czy strona faktycznie wyrenderowała kartę Parfumo (nie stronę błędu/weryfikacji)
        activeAutoSyncInFlight = true;
        try {
            await sleep(350);
            if (banner.isStopped() || doSkip.isInFlight()) return;
            const hasParfumoContent = Boolean(
                document.querySelector(".rating-item[data-type], .p_name_h1, h1") &&
                    !/just a moment|attention required|verify you are human/i.test(document.title || "")
            );
            if (!hasParfumoContent) {
                banner.setStatus(
                    "⏸ Strona Parfumo wymaga uwagi (np. ładowanie lub weryfikacja). Po załadowaniu odśwież albo kliknij „Wyślij”.",
                    "warn"
                );
                return;
            }

            banner.setStatus("⏳ Doładowuję sekcję Audience & Style (Masculine / Modern %)...");
            await ensureAudienceLoaded({ isAborted: () => banner.isStopped() || doSkip.isInFlight() });
            if (banner.isStopped() || doSkip.isInFlight()) return;

            const payload = extractParfumoData();
            payload.mp_id = syncCtx.id;
            payload.mp_token = syncCtx.token;
            const foundCount = METRIC_KEYS.filter((k) => payload[k] !== undefined).length;
            banner.setSkipEnabled(false);
            banner.setStatus(`📤 Wysyłam dane (${foundCount}/7) do MojePerfumy...`);

            const resp = await bridgePost("/api/parfumo", payload);
            await advanceAfterResponse(resp, banner);
        } catch (err) {
            console.error("[MojePerfumy Auto-Sync]", err);
            if (isAuthExpiredError(err)) {
                clearSyncHash();
                clearSyncContext();
                banner.hideControls();
            } else {
                banner.setSkipEnabled(true);
            }
            const hint =
                err && typeof err.status === "number"
                    ? ""
                    : " Upewnij się, że aplikacja jest otwarta.";
            banner.setStatus(
                `⚠ Błąd komunikacji z MojePerfumy (${err.message}).${hint}`,
                "error"
            );
        } finally {
            activeAutoSyncInFlight = false;
        }
    }

    // ------------------------------------------------------------------
    // Ręczny przycisk na stronie zapachu (1-klik bezpośredni zapis + kopia zapasowa do schowka)
    // ------------------------------------------------------------------
    function createFloatingButton() {
        if (document.getElementById("mp-parfumo-copy-btn")) return;

        const btn = document.createElement("button");
        btn.id = "mp-parfumo-copy-btn";
        btn.type = "button";
        btn.textContent = "✦ Wyślij do MojePerfumy";
        btn.title =
            "Wysyła oceny, Masculine/Modern % i link bezpośrednio do otwartej aplikacji MojePerfumy (skrót: Alt+M). Gdy aplikacja jest zamknięta, kopiuje do schowka.";

        Object.assign(btn.style, {
            position: "fixed",
            right: "20px",
            bottom: "20px",
            zIndex: "2147483647",
            padding: "10px 16px",
            borderRadius: "10px",
            border: "1px solid #D4AF37",
            background: "#181A20",
            color: "#F5E6B3",
            fontFamily: "system-ui, -apple-system, Segoe UI, sans-serif",
            fontSize: "13px",
            fontWeight: "600",
            cursor: "pointer",
            boxShadow: "0 6px 20px rgba(0, 0, 0, 0.35)",
            transition: "transform 0.12s ease, background 0.15s ease, border-color 0.15s ease",
        });

        btn.addEventListener("mouseenter", () => {
            btn.style.transform = "translateY(-1px)";
            btn.style.background = "#232630";
        });
        btn.addEventListener("mouseleave", () => {
            btn.style.transform = "translateY(0)";
            btn.style.background = "#181A20";
        });

        let resetTimer = null;
        let busy = false;

        async function runSendOrCopy() {
            if (busy || activeAutoSyncInFlight) return;
            busy = true;
            if (resetTimer) clearTimeout(resetTimer);
            btn.textContent = "⏳ Doładowuję Masculine / Modern...";
            btn.style.borderColor = "#D4AF37";
            btn.style.color = "#F5E6B3";

            try {
                await ensureAudienceLoaded({ allowUserCancel: true });
                const payload = extractParfumoData();
                // Jeśli Auto-Sync czekał (pauza po weryfikacji), dołącz token i wznów kolejkę
                const resumingQueue = Boolean(
                    activeAutoSyncCtx && activeAutoSyncBanner && !activeAutoSyncBanner.isStopped()
                );
                if (resumingQueue) {
                    payload.mp_id = activeAutoSyncCtx.id;
                    payload.mp_token = activeAutoSyncCtx.token;
                }
                const foundCount = METRIC_KEYS.filter((k) => payload[k] !== undefined).length;
                const shortSummary = formatShortSummary(payload);
                // Do schowka nie zapisujemy poufnego tokenu sesyjnego mp_token / mp_id
                const clipboardPayload = { ...payload };
                delete clipboardPayload.mp_token;
                delete clipboardPayload.mp_id;
                const jsonStr = JSON.stringify(clipboardPayload);

                let sentDirect = false;
                let bridgeResp = null;
                try {
                    bridgeResp = await bridgePost("/api/parfumo", payload, 2500);
                    sentDirect = Boolean(bridgeResp && bridgeResp.ok);
                } catch (err) {
                    sentDirect = false;
                    if (resumingQueue && isAuthExpiredError(err)) {
                        clearSyncHash();
                        clearSyncContext();
                        if (activeAutoSyncBanner) activeAutoSyncBanner.hideControls();
                    }
                }

                // Kopiuj do schowka wyłącznie jako zapas, gdy nie udało się wysłać bezpośrednio do aplikacji
                let copied = false;
                if (!sentDirect) {
                    try {
                        await copyToClipboard(jsonStr);
                        copied = true;
                    } catch (_err) {
                        copied = false;
                    }
                }

                console.debug("[MojePerfumy]", sentDirect ? "Wysłano bezpośrednio:" : (copied ? "Skopiowano:" : "Błąd zapisu:"), clipboardPayload);

                if (sentDirect && foundCount === 0) {
                    btn.textContent = "⚠ Wysłano link (brak ocen na tej stronie)";
                    btn.style.borderColor = "#E6A23C";
                    btn.style.color = "#FFE0A3";
                } else if (sentDirect) {
                    btn.textContent = `✓ Wysłano do MojePerfumy (${foundCount}/7) ${shortSummary}`;
                    btn.style.borderColor = "#4CAF50";
                    btn.style.color = "#A5F3B2";
                } else if (copied) {
                    btn.textContent = `📋 Skopiowano (Ctrl+Shift+V) (${foundCount}/7) ${shortSummary}`;
                    btn.style.borderColor = "#E6A23C";
                    btn.style.color = "#FFE0A3";
                } else {
                    btn.textContent = "⚠ Brak połączenia z aplikacją i błędy schowka";
                    btn.style.borderColor = "#E57373";
                    btn.style.color = "#FFCDD2";
                }

                if (sentDirect && resumingQueue && activeAutoSyncBanner) {
                    await advanceAfterResponse(bridgeResp, activeAutoSyncBanner);
                } else if (sentDirect && bridgeResp && !bridgeResp.sync_active) {
                    clearSyncContext();
                }
            } catch (err) {
                console.error("[MojePerfumy]", err);
                btn.textContent = "⚠ Błąd odczytu (sprawdź konsolę)";
                btn.style.borderColor = "#E57373";
                btn.style.color = "#FFCDD2";
            } finally {
                busy = false;
                resetTimer = setTimeout(() => {
                    btn.textContent = "✦ Wyślij do MojePerfumy";
                    btn.style.borderColor = "#D4AF37";
                    btn.style.color = "#F5E6B3";
                }, 4200);
            }
        }

        btn.addEventListener("click", runSendOrCopy);
        document.addEventListener("keydown", (ev) => {
            if (ev.altKey && !ev.ctrlKey && !ev.metaKey && ev.key.toLowerCase() === "m") {
                const target = ev.target;
                if (
                    target &&
                    (target.isContentEditable ||
                        target.tagName === "INPUT" ||
                        target.tagName === "TEXTAREA" ||
                        target.tagName === "SELECT")
                ) {
                    return;
                }
                ev.preventDefault();
                runSendOrCopy();
            }
        });

        document.body.appendChild(btn);
    }

    createFloatingButton();
    if (sync.active) {
        runDetailAutoSync(sync);
    }
})();
