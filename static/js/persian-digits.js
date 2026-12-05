/* Global Persian Digit Localization for Text, Inputs, and HTMX Swaps */
(function () {
    const FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";
    const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "TEXTAREA", "CODE", "PRE", "NOSCRIPT"]);

    window.toFaDigits = function (val) {
        if (val === null || val === undefined) return "";
        return String(val).replace(/\d/g, (d) => FA_DIGITS[d]);
    };

    window.toEnDigits = function (val) {
        if (val === null || val === undefined) return "";
        return String(val)
            .replace(/[۰-۹]/g, (d) => String(FA_DIGITS.indexOf(d)))
            .replace(/[٠-٩]/g, (d) => String("٠١٢٣٤٥٦٧٨٩".indexOf(d)));
    };

    window.parseFaInt = function (val) {
        const clean = window.toEnDigits(val || "0").replace(/[^\d]/g, "");
        return parseInt(clean || "0", 10) || 0;
    };

    function localizeTree(root) {
        if (!root) return;
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
            acceptNode(node) {
                const parent = node.parentElement;
                if (!parent || SKIP_TAGS.has(parent.tagName)) return NodeFilter.FILTER_REJECT;
                if (parent.closest("[data-no-fa]")) return NodeFilter.FILTER_REJECT;
                return /\d/.test(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
            },
        });
        const nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);
        for (const n of nodes) {
            n.nodeValue = window.toFaDigits(n.nodeValue);
        }

        if (root.querySelectorAll) {
            root.querySelectorAll('input[type="text"], input[type="tel"], input[type="search"]').forEach((inp) => {
                if (inp.placeholder && /\d/.test(inp.placeholder)) {
                    inp.placeholder = window.toFaDigits(inp.placeholder);
                }
                if (inp.value && /\d/.test(inp.value) && !inp.closest("[data-no-fa]")) {
                    inp.value = window.toFaDigits(inp.value);
                }
            });
        }
    }

    window.localizePersianDigits = localizeTree;

    document.addEventListener("DOMContentLoaded", () => localizeTree(document.body));
    document.addEventListener("htmx:afterSwap", (e) => localizeTree(e.target));
    document.addEventListener("htmx:oobAfterSwap", (e) => localizeTree(e.target));

    document.addEventListener("input", (e) => {
        const el = e.target;
        if (!el || el.tagName !== "INPUT") return;
        if (["text", "tel", "search"].includes(el.type) && /\d/.test(el.value) && !el.closest("[data-no-fa]")) {
            const pos = el.selectionStart;
            el.value = window.toFaDigits(el.value);
            if (typeof pos === "number") {
                try { el.setSelectionRange(pos, pos); } catch (_) {}
            }
        }
    });
})();
