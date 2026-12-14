/* Lightweight Self-Hosted Persian Jalali Datepicker - Zero External Dependencies */
(function () {
    const MONTHS = [
        "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
        "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"
    ];
    const WEEKDAYS = ["ش", "ی", "د", "س", "چ", "پ", "ج"];

    function g2j(gy, gm, gd) {
        const gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
        const gy2 = gm > 2 ? gy + 1 : gy;
        let days = 355666 + 365 * gy + Math.floor((gy2 + 3) / 4) - Math.floor((gy2 + 99) / 100) + Math.floor((gy2 + 399) / 400) + gd + gdm[gm - 1];
        let jy = -1595 + 33 * Math.floor(days / 12053);
        days %= 12053;
        jy += 4 * Math.floor(days / 1461);
        days %= 1461;
        if (days > 365) {
            jy += Math.floor((days - 1) / 365);
            days = (days - 1) % 365;
        }
        const jm = days < 186 ? 1 + Math.floor(days / 31) : 7 + Math.floor((days - 186) / 30);
        const jd = days < 186 ? 1 + (days % 31) : 1 + ((days - 186) % 30);
        return [jy, jm, jd];
    }

    function j2g(jy, jm, jd) {
        jy += 1595;
        let days = -355668 + 365 * jy + Math.floor(jy / 33) * 8 + Math.floor(((jy % 33) + 3) / 4) + jd + (jm < 7 ? (jm - 1) * 31 : (jm - 7) * 30 + 186);
        let gy = 400 * Math.floor(days / 146097);
        days %= 146097;
        if (days > 36524) {
            days--;
            gy += 100 * Math.floor(days / 36524);
            days %= 36524;
            if (days >= 365) days++;
        }
        gy += 4 * Math.floor(days / 1461);
        days %= 1461;
        if (days > 365) {
            gy += Math.floor((days - 1) / 365);
            days = (days - 1) % 365;
        }
        let gd = days + 1;
        const isLeap = (gy % 4 === 0 && gy % 100 !== 0) || gy % 400 === 0;
        const sal = [0, 31, isLeap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
        let gm = 0;
        while (gm < 13 && gd > sal[gm]) {
            gd -= sal[gm];
            gm++;
        }
        return new Date(gy, gm - 1, gd);
    }

    function daysInJalaliMonth(jy, jm) {
        if (jm <= 6) return 31;
        if (jm <= 11) return 30;
        const g = j2g(jy, 12, 30);
        const [cy] = g2j(g.getFullYear(), g.getMonth() + 1, g.getDate());
        return cy === jy ? 30 : 29;
    }

    function toFa(num) {
        return String(num).replace(/\d/g, d => "۰۱۲۳۴۵۶۷۸۹"[d]);
    }

    const now = new Date();
    const todayJ = g2j(now.getFullYear(), now.getMonth() + 1, now.getDate());
    let viewY = todayJ[0];
    let viewM = todayJ[1];
    let activeInput = null;

    const popup = document.createElement("div");
    popup.id = "masoorin-jdp";
    popup.className = "jdp-popup";
    popup.style.display = "none";
    document.body.appendChild(popup);

    function render() {
        const firstG = j2g(viewY, viewM, 1);
        const startOffset = (firstG.getDay() + 1) % 7; // Saturday = 0
        const totalDays = daysInJalaliMonth(viewY, viewM);

        let html = `
            <div class="jdp-head">
                <button type="button" class="jdp-nav" data-dir="-1" aria-label="ماه قبل">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"></polyline></svg>
                </button>
                <div class="jdp-title">${MONTHS[viewM - 1]} ${toFa(viewY)}</div>
                <button type="button" class="jdp-nav" data-dir="1" aria-label="ماه بعد">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"></polyline></svg>
                </button>
            </div>
            <div class="jdp-weekdays">${WEEKDAYS.map(w => `<span>${w}</span>`).join("")}</div>
            <div class="jdp-days">
        `;

        for (let i = 0; i < startOffset; i++) {
            html += `<span class="jdp-empty"></span>`;
        }

        const allowPast = activeInput && activeInput.hasAttribute("data-jdp-allow-past");
        for (let d = 1; d <= totalDays; d++) {
            const isToday = viewY === todayJ[0] && viewM === todayJ[1] && d === todayJ[2];
            const isPast =
                viewY < todayJ[0] ||
                (viewY === todayJ[0] && viewM < todayJ[1]) ||
                (viewY === todayJ[0] && viewM === todayJ[1] && d < todayJ[2]);
            const isDisabled = !allowPast && isPast;
            const valStr = `${viewY}/${String(viewM).padStart(2, "0")}/${String(d).padStart(2, "0")}`;
            const isSelected = activeInput && activeInput.value === valStr;
            html += `<button type="button" class="jdp-day ${isToday ? "today" : ""} ${isSelected ? "selected" : ""} ${isDisabled ? "disabled" : ""}" data-val="${valStr}" ${isDisabled ? "disabled" : ""}>${toFa(d)}</button>`;
        }

        html += `</div>
            <div class="jdp-foot">
                <button type="button" class="jdp-today-btn">امروز</button>
                <button type="button" class="jdp-clear-btn">پاک کردن</button>
            </div>`;
        popup.innerHTML = html;
        if (window.localizePersianDigits) window.localizePersianDigits(popup);
    }

    function openFor(input) {
        activeInput = input;
        const cleanVal = window.toEnDigits ? window.toEnDigits(input.value) : input.value;
        if (cleanVal && /^\d{4}\/\d{2}\/\d{2}$/.test(cleanVal)) {
            const parts = cleanVal.split("/").map(Number);
            viewY = parts[0];
            viewM = parts[1];
        } else {
            viewY = todayJ[0];
            viewM = todayJ[1];
        }
        render();
        popup.style.display = "block";
        const rect = input.getBoundingClientRect();
        const top = Math.min(rect.bottom + 6, window.innerHeight - popup.offsetHeight - 10);
        const left = Math.max(10, Math.min(rect.left, window.innerWidth - popup.offsetWidth - 10));
        popup.style.top = `${top}px`;
        popup.style.left = `${left}px`;
    }

    popup.addEventListener("click", (e) => {
        e.stopPropagation();
        const nav = e.target.closest(".jdp-nav");
        if (nav) {
            const dir = Number(nav.dataset.dir);
            viewM += dir;
            if (viewM > 12) { viewM = 1; viewY++; }
            if (viewM < 1) { viewM = 12; viewY--; }
            render();
            return;
        }
        const dayBtn = e.target.closest(".jdp-day:not(.disabled)");
        if (dayBtn && activeInput) {
            activeInput.value = window.toFaDigits ? window.toFaDigits(dayBtn.dataset.val) : dayBtn.dataset.val;
            activeInput.dispatchEvent(new Event("change", { bubbles: true }));
            popup.style.display = "none";
            return;
        }
        if (e.target.closest(".jdp-today-btn") && activeInput) {
            const todayStr = `${todayJ[0]}/${String(todayJ[1]).padStart(2, "0")}/${String(todayJ[2]).padStart(2, "0")}`;
            activeInput.value = window.toFaDigits ? window.toFaDigits(todayStr) : todayStr;
            activeInput.dispatchEvent(new Event("change", { bubbles: true }));
            popup.style.display = "none";
            return;
        }
        if (e.target.closest(".jdp-clear-btn") && activeInput) {
            activeInput.value = "";
            activeInput.dispatchEvent(new Event("change", { bubbles: true }));
            popup.style.display = "none";
        }
    });

    document.addEventListener("click", (e) => {
        const jdpInput = e.target.closest("input[data-jdp]");
        if (jdpInput) {
            e.stopPropagation();
            openFor(jdpInput);
        } else if (!popup.contains(e.target)) {
            popup.style.display = "none";
        }
    });
})();
