(() => {
  "use strict";

  const $ = (selector) => document.querySelector(selector);
  const state = { role: sessionStorage.getItem("safarlink.role") || "", token: sessionStorage.getItem("safarlink.token") || "",
    page: "passenger", selectedTrip: null, selectedSeat: null, heldBooking: null, holdTimer: null,
    bookingPage: 1, adminPage: 1, adminPages: 1, charts: {} };

  function notice(message, kind = "info") {
    const el = $("#notice");
    el.className = `alert alert-${kind} mb-4`;
    el.textContent = message;
    window.scrollTo({ top: 0, behavior: "smooth" });
    window.clearTimeout(notice.timer);
    notice.timer = window.setTimeout(() => el.classList.add("d-none"), 6500);
  }

  async function api(path, options = {}) {
    if (!state.token || !state.role) throw new Error(`Connect with ${state.page === "admin" || state.page === "lab" ? "admin" : "passenger"} demo access first.`);
    const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}`, ...(options.headers || {}) } });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
    return body;
  }

  function setBusy(button, busy, label = "Working…") {
    if (!button) return;
    if (busy) { button.dataset.label = button.textContent.trim(); button.disabled = true; button.textContent = label; }
    else { button.disabled = false; if (button.dataset.label) button.textContent = button.dataset.label; }
  }

  function money(value) {
    const amount = Number(value || 0);
    return new Intl.NumberFormat("en-PK", { style: "currency", currency: "PKR", maximumFractionDigits: 0 }).format(amount);
  }

  function dateTime(value) {
    if (!value) return "—";
    let normalized = value;
    if (typeof value === "string" && !/[zZ]|[+-]\d\d:\d\d$/.test(value)) normalized += "Z";
    const parsed = new Date(normalized);
    return Number.isNaN(parsed.getTime()) ? String(value) : new Intl.DateTimeFormat("en-PK", { dateStyle: "medium", timeStyle: "short" }).format(parsed);
  }

  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function switchPage(page) {
    state.page = page;
    document.querySelectorAll(".page-section").forEach((el) => el.classList.toggle("d-none", el.id !== `${page}Page`));
    document.querySelectorAll("[data-page]").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
    if (page === "admin") loadAdminDashboard().catch((err) => notice(err.message, "warning"));
    if (page === "lab") loadLab().catch((err) => notice(err.message, "warning"));
  }

  function openAuth() {
    $("#authPanel").classList.remove("d-none");
    $("#authRole").value = state.page === "admin" || state.page === "lab" ? "admin" : (state.role || "passenger");
    $("#authToken").focus();
  }

  function updateAuthButton() {
    $("#authToggle").textContent = state.role ? `Connected · ${state.role}` : "Demo access";
    $("#authToggle").classList.toggle("connected", Boolean(state.role));
  }

  $("#authToggle").addEventListener("click", openAuth);
  $("#closeAuth").addEventListener("click", () => $("#authPanel").classList.add("d-none"));
  $("#authForm").addEventListener("submit", (event) => {
    event.preventDefault();
    state.role = $("#authRole").value;
    state.token = $("#authToken").value.trim();
    sessionStorage.setItem("safarlink.role", state.role);
    sessionStorage.setItem("safarlink.token", state.token);
    $("#authToken").value = "";
    $("#authPanel").classList.add("d-none");
    updateAuthButton();
    notice(`Connected as ${state.role}.`, "success");
    if (state.role === "passenger") loadBookings().catch((err) => notice(err.message, "warning"));
    if (state.role === "admin") loadAdminDashboard().catch((err) => notice(err.message, "warning"));
  });
  document.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => switchPage(button.dataset.page)));

  $("#departureDate").min = new Date().toISOString().slice(0, 10);
  $("#searchForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("#searchButton"); setBusy(button, true, "Searching…");
    $("#resultsSection").classList.remove("d-none"); $("#tripResults").replaceChildren(element("div", "loading-card col-12", "Checking live departures…"));
    try {
      const params = new URLSearchParams({ origin: $("#origin").value.trim(), destination: $("#destination").value.trim(), departure_date: $("#departureDate").value });
      const result = await api(`/api/passenger/trips/search?${params}`);
      renderTrips(result.items || []);
    } catch (error) { $("#tripResults").replaceChildren(element("div", "empty-state col-12", error.message)); }
    finally { setBusy(button, false); }
  });

  function renderTrips(trips) {
    const root = $("#tripResults"); clear(root);
    $("#resultCount").textContent = `${trips.length} departure${trips.length === 1 ? "" : "s"}`;
    if (!trips.length) { root.append(element("div", "empty-state col-12", "No trips match those locations and date. Try another date or terminal name.")); return; }
    for (const trip of trips) {
      const col = element("div", "col-md-6 col-xl-4");
      const card = element("article", "card trip-card"); const body = element("div", "card-body p-3 p-lg-4");
      const region = element("div", "d-flex justify-content-between align-items-center mb-3");
      region.append(element("span", "soft-badge", trip.owner_region), element("span", "trip-availability", `${trip.saleable_seats} seats available`));
      const route = element("div", "route-pair mb-2"); route.append(document.createTextNode(trip.origin), element("span", "route-arrow", "→"), document.createTextNode(trip.destination));
      body.append(region, route, element("div", "trip-meta mb-3", `${dateTime(trip.departure_at)} · ${trip.route_name}`));
      const bottom = element("div", "d-flex justify-content-between align-items-end border-top pt-3");
      const fare = element("div"); fare.append(element("span", "d-block trip-meta", "Fares from"), element("span", "trip-fare", money(trip.minimum_fare)));
      const action = element("button", "btn btn-outline-secondary btn-sm", "Choose seats"); action.type = "button";
      action.addEventListener("click", () => selectTrip(trip)); bottom.append(fare, action); body.append(bottom); card.append(body); col.append(card); root.append(col);
    }
  }

  async function selectTrip(trip) {
    state.selectedTrip = trip; state.selectedSeat = null; state.heldBooking = null;
    $("#seatSection").classList.remove("d-none"); $("#selectedTripMeta").textContent = `${trip.origin} to ${trip.destination} · ${dateTime(trip.departure_at)} · ${trip.owner_region}`;
    $("#holdPanel").classList.add("d-none"); $("#holdButton").disabled = true;
    $("#seatGrid").replaceChildren(element("div", "loading-card", "Loading seat inventory…"));
    $("#seatSection").scrollIntoView({ behavior: "smooth", block: "start" });
    await loadSeats();
  }

  async function loadSeats() {
    if (!state.selectedTrip) return;
    try {
      const result = await api(`/api/passenger/trips/${state.selectedTrip.trip_id}/seats`);
      renderSeats(result.items || []);
    } catch (error) { $("#seatGrid").replaceChildren(element("div", "empty-state", error.message)); }
  }

  function renderSeats(seats) {
    const grid = $("#seatGrid"); clear(grid); state.selectedSeat = null;
    if (!seats.length) { grid.append(element("div", "empty-state", "No seat inventory found.")); return; }
    seats.forEach((seat, index) => {
      const button = element("button", "seat-button", seat.seat_label); button.type = "button";
      button.title = `Seat ${seat.seat_label} · ${seat.seat_status.toLowerCase()} · ${money(seat.list_fare)}`;
      button.setAttribute("aria-label", button.title); button.dataset.seat = seat.seat_no;
      if (seat.seat_status !== "AVAILABLE") { button.disabled = true; button.classList.add(seat.seat_status === "HELD" ? "is-held" : "is-booked"); }
      button.addEventListener("click", () => {
        grid.querySelectorAll(".seat-button").forEach((node) => node.classList.remove("is-selected"));
        button.classList.add("is-selected"); state.selectedSeat = seat;
        $("#seatSelectionSummary").textContent = `Seat ${seat.seat_label} · ${seat.seat_class} · ${money(seat.list_fare)}`;
        $("#holdButton").disabled = false;
      });
      grid.append(button);
      if (index % 4 === 1) grid.append(element("span", "seat-aisle"));
    });
  }

  $("#refreshSeats").addEventListener("click", loadSeats);
  $("#holdButton").addEventListener("click", async () => {
    if (!state.selectedTrip || !state.selectedSeat) return;
    const button = $("#holdButton"); setBusy(button, true, "Holding seat…");
    try {
      const result = await api("/api/passenger/bookings/hold", { method: "POST", body: JSON.stringify({ trip_id: state.selectedTrip.trip_id, seat_no: state.selectedSeat.seat_no }) });
      state.heldBooking = result.booking;
      $("#paymentAmount").value = Number(result.booking.quoted_fare).toFixed(2);
      $("#holdReference").textContent = `Booking ${result.booking.booking_reference} · ${result.event_sync === "synced" ? "Activity recorded" : "Activity queued for retry"}`;
      $("#holdPanel").classList.remove("d-none"); startCountdown(result.booking.hold_expires_at);
      notice("Seat held. Complete the simulated payment before the timer expires.", "success");
      await loadSeats(); await loadBookings();
    } catch (error) { notice(error.message, "danger"); await loadSeats(); }
    finally { setBusy(button, false); }
  });

  function startCountdown(expiry) {
    clearInterval(state.holdTimer);
    let value = expiry;
    if (typeof value === "string" && !/[zZ]|[+-]\d\d:\d\d$/.test(value)) value += "Z";
    const deadline = new Date(value).getTime();
    const update = () => {
      const remaining = Math.max(0, Math.floor((deadline - Date.now()) / 1000));
      $("#holdCountdown").textContent = `${String(Math.floor(remaining / 60)).padStart(2, "0")}:${String(remaining % 60).padStart(2, "0")}`;
      if (!remaining) { clearInterval(state.holdTimer); state.heldBooking = null; $("#confirmButton").disabled = true; notice("The seat hold expired. Refresh the seat map to check availability.", "warning"); loadSeats(); }
    };
    $("#confirmButton").disabled = false; update(); state.holdTimer = setInterval(update, 1000);
  }

  $("#confirmButton").addEventListener("click", async () => {
    if (!state.heldBooking) return;
    const button = $("#confirmButton"); setBusy(button, true, "Processing demo payment…");
    try {
      const result = await api("/api/passenger/bookings/confirm", { method: "POST", body: JSON.stringify({
        booking_id: state.heldBooking.booking_id, gateway_event_id: `ui-${crypto.randomUUID()}`,
        amount: $("#paymentAmount").value, simulate_success: true }) });
      clearInterval(state.holdTimer); state.heldBooking = null; $("#holdPanel").classList.add("d-none");
      notice(`Booking confirmed. Payment ${result.payment_id} recorded in SQL Server.`, "success");
      await loadSeats(); await loadBookings();
    } catch (error) { notice(error.message, "danger"); }
    finally { setBusy(button, false); }
  });

  let bookingPageCount = 1;
  async function loadBookings() {
    if (state.role !== "passenger") { $("#bookingHistory").textContent = "Connect as a passenger to view your bookings."; return; }
    $("#bookingHistory").replaceChildren(element("div", "loading-card", "Loading your bookings…"));
    try {
      const result = await api(`/api/passenger/bookings?page=${state.bookingPage}&page_size=8`);
      renderBookings(result);
    } catch (error) { $("#bookingHistory").replaceChildren(element("div", "empty-state", error.message)); }
  }

  function renderBookings(result) {
    const root = $("#bookingHistory"); clear(root);
    bookingPageCount = Math.max(1, Math.ceil(result.total / result.page_size));
    $("#bookingPager").classList.toggle("d-none", result.total <= result.page_size);
    $("#bookingPageLabel").textContent = `Page ${result.page} of ${bookingPageCount} · ${result.total} bookings`;
    $("#bookingPrev").disabled = result.page <= 1; $("#bookingNext").disabled = result.page >= bookingPageCount;
    if (!result.items.length) { root.append(element("div", "empty-state", "No bookings found for this page.")); return; }
    for (const row of result.items) {
      const item = element("article", "booking-item");
      const head = element("div", "d-flex flex-wrap justify-content-between align-items-start gap-2");
      const title = element("div"); title.append(element("div", "fw-bold", `Booking ${row.booking_reference}`), element("div", "small text-secondary mt-1", `Seat ${row.seat_no} · ${row.owner_region} · Departs ${dateTime(row.departure_at)}`));
      const chips = element("div", "d-flex gap-2 flex-wrap"); chips.append(element("span", `status-chip ${String(row.booking_status).toLowerCase()}`, row.booking_status), element("span", `status-chip ${String(row.payment_summary).toLowerCase()}`, row.payment_summary));
      head.append(title, chips); item.append(head);
      const info = element("div", "small text-secondary mt-2"); info.textContent = `Fare ${money(row.quoted_fare)} · Paid ${money(row.net_paid)} · Refund due ${money(row.refundable_balance)}`; item.append(info);
      const actions = element("div", "d-flex gap-2 mt-3 flex-wrap");
      if (["HELD", "CONFIRMED"].includes(row.booking_status)) {
        const cancel = element("button", "btn btn-sm btn-outline-danger", "Cancel booking"); cancel.addEventListener("click", () => cancelBooking(row.booking_id, cancel)); actions.append(cancel);
      }
      if (row.trip_status === "COMPLETED" && ["CONFIRMED", "CANCELLED"].includes(row.booking_status)) {
        const review = element("button", "btn btn-sm btn-outline-secondary", "Write a review"); review.addEventListener("click", () => showReviewForm(item, row)); actions.append(review);
      }
      if (actions.childElementCount) item.append(actions);
      root.append(item);
    }
  }

  async function cancelBooking(id, button) {
    if (!window.confirm("Cancel this booking? Any eligible refund will be recorded as a simulated successful refund.")) return;
    setBusy(button, true, "Cancelling…");
    try { const result = await api(`/api/passenger/bookings/${id}/cancel`, { method: "POST" });
      const refund = result.refund ? ` Refund: ${money(result.refund.amount)}.` : " No refund is currently due.";
      notice(`Booking cancelled.${refund}`, "success"); await loadBookings(); if (state.selectedTrip) await loadSeats();
    } catch (error) { notice(error.message, "danger"); }
    finally { setBusy(button, false); }
  }

  function showReviewForm(container, row) {
    container.querySelector(".review-form")?.remove();
    const form = element("form", "review-form mt-3 p-3 rounded-3"); form.style.background = "#f6f9fa";
    const heading = element("div", "fw-semibold mb-2", "Share your trip feedback");
    const fields = element("div", "row g-2");
    fields.innerHTML = "";
    const ratingCol = element("div", "col-sm-3"); ratingCol.append(element("label", "form-label", "Rating"));
    const rating = document.createElement("select"); rating.className = "form-select form-select-sm"; rating.required = true;
    for (let number = 5; number >= 1; number--) { const option = element("option", "", `${number} / 5`); option.value = String(number); rating.append(option); }
    ratingCol.append(rating);
    const titleCol = element("div", "col-sm-9"); titleCol.append(element("label", "form-label", "Title"));
    const title = document.createElement("input"); title.className = "form-control form-control-sm"; title.maxLength = 100; title.required = true; titleCol.append(title);
    const textCol = element("div", "col-12"); textCol.append(element("label", "form-label", "Review"));
    const text = document.createElement("textarea"); text.className = "form-control form-control-sm"; text.maxLength = 2000; text.rows = 3; text.required = true; textCol.append(text);
    const tagsCol = element("div", "col-12"); tagsCol.append(element("label", "form-label", "Tags (optional)"));
    const tags = document.createElement("select"); tags.className = "form-select form-select-sm"; tags.multiple = true; tags.size = 3;
    for (const tag of ["PUNCTUAL", "COMFORTABLE", "CLEAN", "FRIENDLY_STAFF", "DELAYED"]) { const option = element("option", "", tag.replaceAll("_", " ")); option.value = tag; tags.append(option); }
    tagsCol.append(tags); fields.append(ratingCol, titleCol, textCol, tagsCol);
    const submit = element("button", "btn btn-sm btn-teal mt-3", "Submit review"); submit.type = "submit"; form.append(heading, fields, submit);
    form.addEventListener("submit", async (event) => {
      event.preventDefault(); setBusy(submit, true, "Submitting…");
      try {
        await api("/api/passenger/reviews", { method: "POST", body: JSON.stringify({ booking_id: row.booking_id,
          rating: Number(rating.value), title: title.value.trim(), text: text.value.trim(),
          tags: Array.from(tags.selectedOptions, (option) => option.value), aspects: {}, idempotency_key: crypto.randomUUID() }) });
        notice("Thank you. Your review was submitted for moderation.", "success"); form.remove();
      } catch (error) { notice(error.message, "danger"); }
      finally { setBusy(submit, false); }
    });
    container.append(form); form.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  $("#refreshBookings").addEventListener("click", loadBookings);
  $("#bookingPrev").addEventListener("click", () => { state.bookingPage = Math.max(1, state.bookingPage - 1); loadBookings(); });
  $("#bookingNext").addEventListener("click", () => { state.bookingPage = Math.min(bookingPageCount, state.bookingPage + 1); loadBookings(); });

  async function loadAdminDashboard() {
    if (state.role !== "admin") { $("#analyticsCards").replaceChildren(element("div", "col-12", "Connect with admin demo access to load current data.")); return; }
    $("#analyticsCards").replaceChildren(element("div", "col-12", "Loading live SQL analytics…"));
    try {
      const [analytics, mongo, outbox] = await Promise.all([api("/api/admin/analytics"), api("/api/admin/mongodb/health"), api("/api/admin/outbox/status")]);
      renderAnalytics(analytics); renderMongoHealth(mongo); renderOutbox(outbox);
    } catch (error) { $("#analyticsCards").replaceChildren(element("div", "col-12", error.message)); throw error; }
  }

  function renderAnalytics(data) {
    const cards = $("#analyticsCards"); clear(cards);
    const revenue = data.revenue || [], occupancy = data.occupancy || [];
    const totalRevenue = revenue.reduce((sum, row) => sum + Number(row.net_revenue || 0), 0);
    const totalBookings = revenue.reduce((sum, row) => sum + Number(row.bookings || 0), 0);
    const avgOccupancy = occupancy.length ? occupancy.reduce((sum, row) => sum + Number(row.average_occupancy_percent || 0), 0) / occupancy.length : 0;
    const values = [["Net revenue", money(totalRevenue), "Successful charges less refunds"], ["Bookings", totalBookings.toLocaleString(), "From booking/payment summary view"], ["Regions reporting", `${revenue.length} / 3`, "Regional SQL results"], ["Average occupancy", `${avgOccupancy.toFixed(1)}%`, "From trip availability view"]];
    for (const [label, value, note] of values) { const col = element("div", "col-6 col-xl-3"); const card = element("div", "metric-card"); card.append(element("div", "metric-label", label), element("div", "metric-value", value), element("div", "metric-note", note)); col.append(card); cards.append(col); }
    drawChart("revenueChart", "revenueChart", "bar", revenue.map((r) => r.owner_region), revenue.map((r) => Number(r.net_revenue)), "Net revenue (PKR)", "revenueFallback", true);
    drawChart("occupancyChart", "occupancyChart", "doughnut", occupancy.map((r) => r.owner_region), occupancy.map((r) => Number(r.average_occupancy_percent)), "Occupancy (%)", "occupancyFallback", false);
  }

  function drawChart(key, canvasId, type, labels, values, label, fallbackId, currency) {
    const canvas = $(`#${canvasId}`), fallback = $(`#${fallbackId}`);
    if (state.charts[key]) state.charts[key].destroy();
    if (!window.Chart) { canvas.classList.add("d-none"); fallback.classList.remove("d-none"); fallback.textContent = labels.length ? labels.map((name, i) => `${name}: ${currency ? money(values[i]) : `${values[i].toFixed(1)}%`}`).join(" · ") : "No analytics rows were returned."; return; }
    canvas.classList.remove("d-none"); fallback.classList.add("d-none");
    state.charts[key] = new Chart(canvas, { type, data: { labels, datasets: [{ label, data: values,
      backgroundColor: type === "doughnut" ? ["#0e9b91", "#254e68", "#82d6c8"] : "#0e9b91",
      borderRadius: type === "bar" ? 7 : 0, borderWidth: type === "doughnut" ? 0 : 1 }] },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: type === "doughnut", position: "bottom" } },
        scales: type === "bar" ? { y: { beginAtZero: true, ticks: { callback: (value) => currency ? `Rs ${Number(value).toLocaleString()}` : value } } } : {} } });
  }

  function renderMongoHealth(data) {
    const root = $("#mongoHealth"); clear(root);
    const top = element("div", "d-flex justify-content-between align-items-center mb-3"); top.append(element("span", "status-chip succeeded", `ROUTER ${data.status.toUpperCase()}`), element("span", "small text-secondary", `${data.shards.length} registered shards`)); root.append(top);
    const table = element("div", "table-responsive"); const t = element("table", "table table-sm align-middle mb-0");
    const head = element("thead"); const hr = element("tr"); ["Collection", ...Object.keys(data.regional_counts.Booking_Activity)].forEach((title) => hr.append(element("th", "", title))); head.append(hr); t.append(head);
    const body = element("tbody");
    for (const [collection, regions] of Object.entries(data.regional_counts)) { const row = element("tr"); row.append(element("td", "fw-semibold", collection)); for (const region of Object.keys(regions)) row.append(element("td", "", Number(regions[region]).toLocaleString())); body.append(row); }
    t.append(body); table.append(t); root.append(table);
    root.append(element("div", "small text-secondary mt-3", data.shards.map((s) => `${s.id}: ${s.replica_set}`).join(" · ")));
  }

  function renderOutbox(data) {
    const root = $("#outboxStatus"); clear(root);
    const grid = element("div", "row g-3");
    [["Pending", data.pending_events], ["Delivered", data.synced_events], ["Max retries", data.maximum_attempts]].forEach(([label, value]) => {
      const col = element("div", "col-4 text-center"); col.append(element("div", "metric-label", label), element("div", "metric-value fs-4", Number(value).toLocaleString())); grid.append(col);
    }); root.append(grid);
    if (data.oldest_pending) root.append(element("div", "small text-warning mt-3", `Oldest pending: ${dateTime(data.oldest_pending)}`));
    else root.append(element("div", "small text-success mt-3", "All recorded events are synchronized."));
  }

  $("#refreshAdmin").addEventListener("click", () => loadAdminDashboard().catch((err) => notice(err.message, "danger")));
  $("#refreshMongo").addEventListener("click", async () => { try { renderMongoHealth(await api("/api/admin/mongodb/health")); } catch (err) { notice(err.message, "danger"); } });
  $("#retryOutbox").addEventListener("click", async () => { const button = $("#retryOutbox"); setBusy(button, true, "Retrying…"); try { await api("/api/admin/mongodb/outbox/retry", { method: "POST" }); renderOutbox(await api("/api/admin/outbox/status")); notice("Pending events were retried.", "success"); } catch (err) { notice(err.message, "danger"); } finally { setBusy(button, false); } });

  const tableConfig = {
    buses: { endpoint: "/api/admin/buses", columns: [["bus_id", "ID"], ["registration_no", "Registration"], ["vehicle_label", "Vehicle"], ["service_class", "Class"], ["home_region", "Region"], ["operational_status", "Status"]], status: ["ACTIVE", "MAINTENANCE", "RETIRED"], key: "bus_id", field: "operational_status" },
    routes: { endpoint: "/api/admin/routes", columns: [["route_id", "ID"], ["route_code", "Code"], ["route_name", "Route"], ["owner_region", "Region"], ["route_status", "Status"]], status: ["DRAFT", "ACTIVE", "RETIRED"], key: "route_id", field: "route_status" },
    trips: { endpoint: "/api/admin/trips", columns: [["trip_id", "ID"], ["route_id", "Route"], ["bus_id", "Bus"], ["departure_at", "Departure"], ["arrival_at", "Arrival"], ["trip_status", "Status"]], status: ["SCHEDULED", "BOARDING", "DEPARTED", "COMPLETED", "CANCELLED"], key: "trip_id", field: "trip_status" },
    passengers: { endpoint: "/api/admin/passengers", columns: [["passenger_id", "ID"], ["full_name", "Passenger"], ["email", "Email"], ["phone", "Phone"], ["home_region", "Region"], ["created_at", "Created"]] },
    bookings: { endpoint: "/api/admin/bookings", columns: [["booking_id", "ID"], ["booking_reference", "Reference"], ["passenger_id", "Passenger"], ["trip_id", "Trip"], ["seat_no", "Seat"], ["booking_status", "Booking"], ["net_paid", "Net paid"], ["payment_summary", "Payment"], ["owner_region", "Region"]] }
  };

  async function loadAdminTable() {
    const button = $("#loadAdminTable"); const config = tableConfig[$("#adminTable").value]; setBusy(button, true, "Loading…");
    $("#adminTableBody").replaceChildren(element("tr", "", "Loading records…"));
    try {
      const result = await api(`${config.endpoint}?page=${state.adminPage}&page_size=20`);
      state.adminPages = Math.max(1, Math.ceil(result.total / result.page_size));
      $("#adminPageLabel").textContent = `Page ${result.page} of ${state.adminPages} · ${result.total} records`;
      $("#adminPrev").disabled = result.page <= 1; $("#adminNext").disabled = result.page >= state.adminPages;
      renderAdminRows(config, result.items || []);
    } catch (error) { $("#adminTableBody").replaceChildren(element("tr", "", error.message)); }
    finally { setBusy(button, false); }
  }

  function renderAdminRows(config, rows) {
    const head = $("#adminTableHead"); clear(head); const header = element("tr"); config.columns.forEach(([, title]) => header.append(element("th", "", title))); if (config.status) header.append(element("th", "", "Update")); head.append(header);
    const body = $("#adminTableBody"); clear(body);
    if (!rows.length) { const row = element("tr"); row.append(element("td", "text-secondary", "No records returned.")); body.append(row); return; }
    for (const data of rows) {
      const row = element("tr");
      for (const [key] of config.columns) {
        const value = data[key]; let display = value;
        if (["created_at", "departure_at", "arrival_at"].includes(key)) display = dateTime(value);
        if (["net_paid"].includes(key)) display = money(value);
        row.append(element("td", "", display === null || display === undefined ? "—" : display));
      }
      if (config.status) {
        const cell = element("td"); const controls = element("div", "d-flex gap-1"); const select = document.createElement("select"); select.className = "form-select form-select-sm";
        config.status.forEach((status) => { const option = element("option", "", status); option.value = status; select.append(option); }); select.value = data[config.field];
        const save = element("button", "btn btn-sm btn-outline-secondary", "Save"); save.addEventListener("click", async () => { setBusy(save, true, "…"); try { await api(`${config.endpoint}/${data[config.key]}`, { method: "PATCH", body: JSON.stringify({ status: select.value }) }); notice("Status updated.", "success"); await loadAdminTable(); } catch (error) { notice(error.message, "danger"); } finally { setBusy(save, false); } });
        controls.append(select, save); cell.append(controls); row.append(cell);
      }
      body.append(row);
    }
  }

  $("#loadAdminTable").addEventListener("click", () => { state.adminPage = 1; loadAdminTable(); });
  $("#adminTable").addEventListener("change", () => { state.adminPage = 1; loadAdminTable(); });
  $("#adminPrev").addEventListener("click", () => { state.adminPage = Math.max(1, state.adminPage - 1); loadAdminTable(); });
  $("#adminNext").addEventListener("click", () => { state.adminPage = Math.min(state.adminPages, state.adminPage + 1); loadAdminTable(); });

  async function loadLab() {
    if (state.role !== "admin") { $("#labContent").replaceChildren(element("div", "col-12", "Connect as admin to load saved experiment outputs.")); return; }
    $("#labContent").replaceChildren(element("div", "col-12 loading-card", "Reading saved Phase 4–8 measurements…"));
    const data = await api("/api/admin/lab/evidence"); renderLab(data);
  }

  function stat(label, value) { const row = element("div", "lab-stat"); row.append(element("span", "text-secondary", label), element("strong", "", value)); return row; }
  function labCard(title, phase, rows) {
    const col = element("div", "col-md-6 col-xl-4"); const card = element("article", "lab-card"); const body = element("div", "card-body");
    body.append(element("p", "eyebrow mb-1", phase.toUpperCase()), element("h2", "h5 mb-3", title)); rows.forEach(([label, value]) => body.append(stat(label, value))); card.append(body); col.append(card); return col;
  }

  function renderLab(data) {
    const root = $("#labContent"); clear(root);
    const fmt = (value, digits = 2) => Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });
    root.append(labCard("Dataset generation", "Phase 4 · Recorded", [["Total records", fmt(data.phase4.total_records, 0)], ["Generation time", `${fmt(data.phase4.generation_seconds)} s`], ["Initial load", `${fmt(data.phase4.initial_load_seconds)} s`], ["Verification checks", fmt(data.phase4.verification_checks_passed, 0)], ["Irregular observations", `${fmt(data.phase4.irregular_record_percent)}%`], ["Captured", dateTime(data.phase4.captured_at)]]));
    root.append(labCard("Relational programming", "Phase 5 · Recorded", [["Analytics queries", fmt(data.phase5.analytics_queries.length, 0)], ["Verified tests", fmt(data.phase5.verified_tests, 0)], ["Captured", dateTime(data.phase5.captured_at)], ...data.phase5.analytics_queries.map((q) => [q.file.split("/").pop(), `${q.actual_rows} rows · ${fmt(q.seconds)} s`])]));
    const qRows = Object.entries(data.phase6.query_measurements).map(([query, variants]) => [query.toUpperCase(), `baseline ${fmt(variants.baseline.median_server_elapsed_ms)} ms / ${fmt(variants.baseline.median_logical_reads, 0)} reads · optimized ${fmt(variants.combined.median_server_elapsed_ms)} ms / ${fmt(variants.combined.median_logical_reads, 0)} reads`]);
    const tradeoff = data.phase6.write_tradeoff;
    root.append(labCard("Query and index experiments", "Phase 6 · Recorded", [["Equality rows", fmt(data.phase6.btree_hash_rows, 0)], ["Payload match", data.phase6.btree_hash_payloads_identical ? "Yes" : "No"], ...Object.entries(data.phase6.btree_hash_equality).map(([kind, v]) => [`${kind} equality`, `${v.logical_reads} reads · ${v.server_elapsed_ms} ms`]), ...qRows, ["Read with index", `${fmt(tradeoff.indexed_read_ms)} ms`], ["Read without index", `${fmt(tradeoff.unindexed_read_ms)} ms`], ["Write throughput indexed", `${fmt(tradeoff.indexed_write_rows_per_second, 0)} rows/s`], ["Index storage", `${fmt(tradeoff.index_bytes / 1024 / 1024)} MiB`]]));
    root.append(labCard("Transactions and recovery", "Phase 7 · Recorded", [["Deadlock error", String(data.phase7.deadlock_error)], ["Deadlock graph", data.phase7.deadlock_graph_captured ? "Captured" : "Not captured"], ["Restore time", `${fmt(data.phase7.restore_elapsed_ms)} ms`], ["RPO target", data.phase7.rpo_target_met ? "Met" : "Not met"], ["RTO target", data.phase7.rto_target_met ? "Met" : "Not met"], ["Captured", dateTime(data.phase7.captured_at)]]));
    root.append(labCard("Distributed systems", "Phase 8 · Recorded", [["Run status", data.phase8.status], ["Cross-shard commit", `${fmt(data.phase8.cross_shard_commit_ms)} ms`], ["Primary election", `${fmt(data.phase8.automatic_election_ms)} ms`], ["Cluster restored", data.phase8.cluster_restored_healthy ? "Healthy" : "Check evidence"], ["Captured", dateTime(data.phase8.captured_at)]]));
    const footer = element("div", "col-12 small text-secondary", data.label); root.append(footer);
  }

  $("#refreshLab").addEventListener("click", () => loadLab().catch((err) => notice(err.message, "danger")));

  updateAuthButton();
  if (state.role === "passenger" && state.token) loadBookings();
  if (state.role === "admin" && state.token) loadAdminDashboard();
})();
