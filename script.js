/* ==========================================================================
   TravelGo Client-Side Interactions
   - Route swap buttons (From <-> To)
   - Interactive Bus Seat Selection + live fare calculation
   - Dynamic Train / Flight / Hotel modal price estimators
   - Auto-dismiss alerts and form date guardrails
   ========================================================================== */

document.addEventListener("DOMContentLoaded", () => {
    initSwapButtons();
    initSeatSelection();
    initTrainBookingModal();
    initFlightBookingModal();
    initHotelBookingModal();
    initDateGuards();
    initAutoDismissAlerts();
});

/**
 * Format an integer amount using Indian locale grouping and symbol.
 */
function formatMoney(amount, symbol = "₹") {
    const num = Math.round(Number(amount) || 0);
    return symbol + num.toLocaleString("en-IN");
}

/**
 * Swap source and destination inputs when clicking the swap icon button.
 */
function initSwapButtons() {
    document.querySelectorAll("[data-swap-source][data-swap-dest]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const srcEl = document.getElementById(btn.dataset.swapSource);
            const dstEl = document.getElementById(btn.dataset.swapDest);
            if (!srcEl || !dstEl) return;
            const temp = srcEl.value;
            srcEl.value = dstEl.value;
            dstEl.value = temp;
        });
    });
}

/**
 * Keep check-out date strictly after check-in date on hotel search forms.
 */
function initDateGuards() {
    document.querySelectorAll("[data-checkin-for]").forEach((checkInInput) => {
        const checkOutInput = document.getElementById(checkInInput.dataset.checkinFor);
        if (!checkOutInput) return;

        const syncMinCheckOut = () => {
            if (!checkInInput.value) return;
            const d = new Date(checkInInput.value + "T00:00:00");
            d.setDate(d.getDate() + 1);
            const minOut = d.toISOString().split("T")[0];
            checkOutInput.min = minOut;
            if (!checkOutInput.value || checkOutInput.value < minOut) {
                checkOutInput.value = minOut;
            }
        };

        checkInInput.addEventListener("change", syncMinCheckOut);
        syncMinCheckOut();
    });
}

/**
 * Interactive bus seat selection grid (`seat_selection.html`).
 */
function initSeatSelection() {
    const seatGrid = document.getElementById("bus-seat-grid");
    if (!seatGrid) return;

    const pricePerSeat = Number(seatGrid.dataset.price || 0);
    const maxSeats = Number(seatGrid.dataset.maxSeats || 6);
    const currency = seatGrid.dataset.currency || "₹";

    const hiddenInput = document.getElementById("selected-seats-input");
    const seatsDisplay = document.getElementById("selected-seats-display");
    const countDisplay = document.getElementById("selected-count-display");
    const totalDisplay = document.getElementById("total-fare-display");
    const submitBtn = document.getElementById("confirm-bus-btn");
    const limitWarning = document.getElementById("seat-limit-warning");

    const selected = new Set(
        (hiddenInput?.value || "")
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
    );

    const refreshSummary = () => {
        const list = Array.from(selected).sort();
        if (hiddenInput) hiddenInput.value = list.join(",");
        if (countDisplay) countDisplay.textContent = String(list.length);
        if (totalDisplay) totalDisplay.textContent = formatMoney(list.length * pricePerSeat, currency);
        if (submitBtn) submitBtn.disabled = list.length === 0;

        if (seatsDisplay) {
            if (list.length === 0) {
                seatsDisplay.innerHTML = '<span class="text-muted small">No seats selected yet</span>';
            } else {
                seatsDisplay.innerHTML = list
                    .map((seat) => `<span class="badge bg-success me-1 mb-1 px-2 py-1">${seat}</span>`)
                    .join("");
            }
        }
    };

    seatGrid.querySelectorAll(".seat-btn:not(:disabled)").forEach((btn) => {
        const seatCode = btn.dataset.seat;
        if (selected.has(seatCode)) {
            btn.classList.add("selected");
        }

        btn.addEventListener("click", () => {
            if (selected.has(seatCode)) {
                selected.delete(seatCode);
                btn.classList.remove("selected");
                if (limitWarning) limitWarning.classList.add("d-none");
            } else {
                if (selected.size >= maxSeats) {
                    if (limitWarning) {
                        limitWarning.textContent = `Maximum ${maxSeats} seats allowed per booking.`;
                        limitWarning.classList.remove("d-none");
                    }
                    return;
                }
                selected.add(seatCode);
                btn.classList.add("selected");
                if (limitWarning) limitWarning.classList.add("d-none");
            }
            refreshSummary();
        });
    });

    refreshSummary();
}

/**
 * Populate the Train booking modal and recalculate ticket total dynamically.
 */
function initTrainBookingModal() {
    const modalEl = document.getElementById("trainBookingModal");
    if (!modalEl) return;

    const classSelect = document.getElementById("train-class-select");
    const paxInput = document.getElementById("train-pax-count");
    const totalEl = document.getElementById("train-modal-total");
    let classPrices = {};

    const updateTotal = () => {
        const unit = Number(classPrices[classSelect.value] || 0);
        const count = Math.max(1, Number(paxInput.value || 1));
        if (totalEl) totalEl.textContent = formatMoney(unit * count);
    };

    modalEl.addEventListener("show.bs.modal", (event) => {
        const trigger = event.relatedTarget;
        if (!trigger) return;

        document.getElementById("train-id-input").value = trigger.dataset.trainId || "";
        document.getElementById("train-modal-title").textContent =
            `${trigger.dataset.trainName} (${trigger.dataset.trainNumber})`;
        document.getElementById("train-modal-route").textContent =
            `${trigger.dataset.source} → ${trigger.dataset.destination} · ${trigger.dataset.journeyDate}`;
        document.getElementById("train-date-input").value = trigger.dataset.journeyDate || "";

        try {
            classPrices = JSON.parse(trigger.dataset.classes || "{}");
        } catch {
            classPrices = {};
        }

        classSelect.innerHTML = "";
        Object.entries(classPrices).forEach(([clsName, price]) => {
            const opt = document.createElement("option");
            opt.value = clsName;
            opt.textContent = `${clsName} — ${formatMoney(price)} / passenger`;
            classSelect.appendChild(opt);
        });

        paxInput.value = "1";
        updateTotal();
    });

    classSelect?.addEventListener("change", updateTotal);
    paxInput?.addEventListener("input", updateTotal);
}

/**
 * Populate the Flight booking modal and recalculate ticket total dynamically.
 */
function initFlightBookingModal() {
    const modalEl = document.getElementById("flightBookingModal");
    if (!modalEl) return;

    const cabinSelect = document.getElementById("flight-cabin-select");
    const paxInput = document.getElementById("flight-pax-count");
    const totalEl = document.getElementById("flight-modal-total");
    const multipliers = { Economy: 1.0, "Premium Economy": 1.35, Business: 2.1 };
    let basePrice = 0;

    const updateTotal = () => {
        const mult = multipliers[cabinSelect.value] || 1.0;
        const unit = Math.round(basePrice * mult);
        const count = Math.max(1, Number(paxInput.value || 1));
        if (totalEl) totalEl.textContent = formatMoney(unit * count);
    };

    modalEl.addEventListener("show.bs.modal", (event) => {
        const trigger = event.relatedTarget;
        if (!trigger) return;

        basePrice = Number(trigger.dataset.basePrice || 0);
        document.getElementById("flight-id-input").value = trigger.dataset.flightId || "";
        document.getElementById("flight-date-input").value = trigger.dataset.departureDate || "";
        document.getElementById("flight-modal-title").textContent =
            `${trigger.dataset.airline} (${trigger.dataset.flightNumber})`;
        document.getElementById("flight-modal-route").textContent =
            `${trigger.dataset.source} → ${trigger.dataset.destination} · ${trigger.dataset.departureDate}`;

        cabinSelect.value = "Economy";
        paxInput.value = "1";
        updateTotal();
    });

    cabinSelect?.addEventListener("change", updateTotal);
    paxInput?.addEventListener("input", updateTotal);
}

/**
 * Populate the Hotel booking modal and calculate nights × rooms total live.
 */
function initHotelBookingModal() {
    const modalEl = document.getElementById("hotelBookingModal");
    if (!modalEl) return;

    const roomsInput = document.getElementById("hotel-rooms-input");
    const checkInInput = document.getElementById("hotel-checkin-input");
    const checkOutInput = document.getElementById("hotel-checkout-input");
    const nightsEl = document.getElementById("hotel-nights-label");
    const totalEl = document.getElementById("hotel-modal-total");
    let pricePerNight = 0;

    const updateTotal = () => {
        let nights = 1;
        if (checkInInput.value && checkOutInput.value) {
            const start = new Date(checkInInput.value + "T00:00:00");
            const end = new Date(checkOutInput.value + "T00:00:00");
            nights = Math.max(1, Math.round((end - start) / (1000 * 60 * 60 * 24)));
        }
        const rooms = Math.max(1, Number(roomsInput.value || 1));
        if (nightsEl) nightsEl.textContent = `${nights} night${nights > 1 ? "s" : ""}`;
        if (totalEl) totalEl.textContent = formatMoney(pricePerNight * nights * rooms);
    };

    modalEl.addEventListener("show.bs.modal", (event) => {
        const trigger = event.relatedTarget;
        if (!trigger) return;

        pricePerNight = Number(trigger.dataset.price || 0);
        document.getElementById("hotel-id-input").value = trigger.dataset.hotelId || "";
        document.getElementById("hotel-modal-title").textContent = trigger.dataset.hotelName || "";
        document.getElementById("hotel-modal-location").textContent =
            `${trigger.dataset.location} · ${trigger.dataset.category}`;
        checkInInput.value = trigger.dataset.checkIn || "";
        checkOutInput.value = trigger.dataset.checkOut || "";
        roomsInput.value = "1";
        roomsInput.max = Math.min(4, Number(trigger.dataset.availableRooms || 4));
        updateTotal();
    });

    roomsInput?.addEventListener("input", updateTotal);
    checkInInput?.addEventListener("change", updateTotal);
    checkOutInput?.addEventListener("change", updateTotal);
}

/**
 * Gently auto-dismiss informational flash banners after 6 seconds.
 */
function initAutoDismissAlerts() {
    document.querySelectorAll(".alert[data-auto-dismiss='true']").forEach((el) => {
        setTimeout(() => {
            if (window.bootstrap && bootstrap.Alert) {
                bootstrap.Alert.getOrCreateInstance(el).close();
            }
        }, 6000);
    });
}
