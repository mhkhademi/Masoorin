/* Global Luxury Custom Dropdown Enhancer for All <select> Elements */
(function () {
    const CHEVRON_SVG =
        '<svg class="m-select-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"></polyline></svg>';
    const CHECK_SVG =
        '<svg class="m-select-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>';

    const nativeProtoDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");

    function closeAll(exceptWrap) {
        document.querySelectorAll(".m-select-wrap.open").forEach((w) => {
            if (w !== exceptWrap) w.classList.remove("open");
        });
    }

    function enhanceSelect(sel) {
        if (!sel || sel.dataset.customSelectInit === "1" || sel.multiple) return;
        sel.dataset.customSelectInit = "1";

        const wrap = document.createElement("div");
        wrap.className = "m-select-wrap";
        sel.parentNode.insertBefore(wrap, sel);
        wrap.appendChild(sel);
        sel.classList.add("m-select-native");

        const trigger = document.createElement("button");
        trigger.type = "button";
        trigger.className = "m-select-trigger";
        trigger.innerHTML = `<span class="m-select-text"></span>${CHEVRON_SVG}`;
        wrap.appendChild(trigger);

        const menu = document.createElement("div");
        menu.className = "m-select-menu";
        wrap.appendChild(menu);

        function buildOptions() {
            menu.innerHTML = "";
            Array.from(sel.options).forEach((opt) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "m-select-option" + (opt.value === sel.value ? " is-selected" : "");
                btn.dataset.value = opt.value;
                const labelText = window.toFaDigits ? toFaDigits(opt.textContent) : opt.textContent;
                btn.innerHTML = `<span>${labelText}</span>${CHECK_SVG}`;
                btn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    nativeProtoDesc.set.call(sel, opt.value);
                    syncState();
                    wrap.classList.remove("open");
                    sel.dispatchEvent(new Event("change", { bubbles: true }));
                });
                menu.appendChild(btn);
            });
        }

        function syncState() {
            const selectedOpt = sel.options[sel.selectedIndex];
            const textEl = trigger.querySelector(".m-select-text");
            const txt = selectedOpt ? selectedOpt.textContent : "";
            textEl.textContent = window.toFaDigits ? toFaDigits(txt) : txt;
            menu.querySelectorAll(".m-select-option").forEach((btn) => {
                btn.classList.toggle("is-selected", btn.dataset.value === sel.value);
            });
        }

        Object.defineProperty(sel, "value", {
            configurable: true,
            get() {
                return nativeProtoDesc.get.call(sel);
            },
            set(v) {
                nativeProtoDesc.set.call(sel, v);
                syncState();
            },
        });

        trigger.addEventListener("click", (e) => {
            e.stopPropagation();
            const isOpen = wrap.classList.contains("open");
            closeAll(wrap);
            wrap.classList.toggle("open", !isOpen);
        });

        sel.addEventListener("change", syncState);
        buildOptions();
        syncState();
    }

    function enhanceAll(root) {
        if (!root || !root.querySelectorAll) return;
        root.querySelectorAll("select").forEach(enhanceSelect);
    }

    document.addEventListener("click", () => closeAll(null));
    document.addEventListener("DOMContentLoaded", () => enhanceAll(document));
    document.addEventListener("htmx:afterSwap", (e) => enhanceAll(e.target));
    document.addEventListener("htmx:oobAfterSwap", (e) => enhanceAll(e.target));
})();
