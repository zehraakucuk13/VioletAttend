"use strict";

const state = {
  route: "dashboard",
  health: null,
  dashboard: null,
  groups: [],
  students: [],
  selectedGroupId: null,
  sessions: [],
  settings: {},
  enrollment: {
    id: null,
    poses: ["frontal_01", "left", "right", "up", "down", "frontal_02", "variation"],
    reviewSessionId: null,
    index: 0,
    stream: null,
    active: false,
    sending: false,
    timer: null,
  },
  attendance: {
    sessionId: null,
    source: "camera",
    stream: null,
    groupId: null,
    recorder: null,
    recordingStream: null,
    recordedChunks: [],
    motion: null,
    recognitionRequest: null,
    ending: false,
    roster: [],
    present: new Set(),
  },
  selectedRecordSession: null,
  groupTarget: null,
};

const poseCopy = {
  frontal_01: ["Look straight ahead", "Keep your face centered in the guide and hold still."],
  left: ["Turn toward the left marker", "Move only your head, then hold the position briefly."],
  right: ["Turn toward the right marker", "Keep your face inside the guide while turning."],
  up: ["Raise your chin", "Look toward the upper marker and hold still."],
  down: ["Lower your chin", "Look toward the lower marker without leaving the guide."],
  frontal_02: ["Look straight ahead again", "Return to the center and hold still for the second front photo."],
  variation: ["Turn your head slightly to either side", "Keep your chin level, then hold still for the photo."],
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

async function api(path, options = {}) {
  const config = { ...options, headers: { ...(options.headers || {}) } };
  if (config.body && typeof config.body !== "string") {
    config.headers["Content-Type"] = "application/json";
    config.body = JSON.stringify(config.body);
  }
  const response = await fetch(path, config);
  const type = response.headers.get("content-type") || "";
  const payload = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    throw new Error(payload?.error || payload || `Request failed (${response.status})`);
  }
  return payload;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function localDateInput(date = new Date()) {
  const offset = date.getTimezoneOffset() * 60000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 10);
}

function formatDate(value) {
  if (!value) return "—";
  const parsed = value.length === 10 ? new Date(`${value}T12:00:00`) : new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en", { day: "2-digit", month: "short", year: "numeric" }).format(parsed);
}

function formatTime(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en", { hour: "2-digit", minute: "2-digit" }).format(parsed);
}

function initials(name) {
  return String(name || "Person").split(/\s+/).slice(0, 2).map(part => part[0]?.toUpperCase() || "").join("");
}

function profileAvatar(person) {
  if (person.profile_image) return `<div class="student-avatar"><img src="${escapeHtml(person.profile_image)}" alt=""></div>`;
  return `<div class="student-avatar">${escapeHtml(initials(person.full_name))}</div>`;
}

function toast(title, message = "") {
  const region = $("#toast-region");
  const node = document.createElement("div");
  node.className = "toast";
  node.innerHTML = `<div><strong>${escapeHtml(title)}</strong>${message ? `<span>${escapeHtml(message)}</span>` : ""}</div>`;
  region.appendChild(node);
  setTimeout(() => node.remove(), 4300);
}

function openModal(id) {
  const modal = document.getElementById(id);
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
}

function closeModal(id) {
  const modal = document.getElementById(id);
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
  if (!$(".modal-backdrop.open")) document.body.style.overflow = "";
  if (id === "enrollment-modal") {
    const reviewSessionId = state.enrollment.reviewSessionId;
    state.enrollment.reviewSessionId = null;
    cancelEnrollment();
    if (reviewSessionId) reviewUnknowns(reviewSessionId);
  }
}

function navigate(route) {
  state.route = route;
  $$(".page").forEach(page => page.classList.toggle("active", page.id === `page-${route}`));
  $$(".nav-item").forEach(item => item.classList.toggle("active", item.dataset.route === route));
  const labels = {
    dashboard: ["OVERVIEW", "Dashboard"], students: ["GROUP DIRECTORY", "Groups & people"],
    attendance: ["REAL-TIME", "Live attendance"], records: ["HISTORY", "Records"],
    settings: ["CONFIGURATION", "Settings"],
  };
  $("#page-eyebrow").textContent = labels[route][0];
  $("#page-title").textContent = labels[route][1];
  $(".sidebar").classList.remove("open");
  if (route === "dashboard") loadDashboard();
  if (route === "students") loadGroups();
  if (route === "attendance") loadSessions();
  if (route === "records") loadSessions().then(renderRecordsSessions);
  if (route === "settings") loadSettings();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function loadHealth() {
  try {
    state.health = await api("/api/health");
    const ready = state.health.face_models_ready;
    $("#system-dot").classList.toggle("ready", ready);
    $("#system-label").textContent = ready ? "System ready" : "Setup required";
    $("#system-detail").textContent = ready ? `OpenCV ${state.health.opencv_version}` : "Face models unavailable";
    $("#check-model").classList.toggle("active", ready);
  } catch (error) {
    $("#system-label").textContent = "System offline";
    $("#system-detail").textContent = error.message;
  }
}

async function loadDashboard() {
  try {
    const [dashboard] = await Promise.all([api("/api/dashboard"), loadHealth()]);
    state.dashboard = dashboard;
    $("#stat-students").textContent = dashboard.student_count;
    $("#stat-sessions").textContent = dashboard.sessions_today;
    $("#stat-recognized").textContent = dashboard.recognized_today;
    $("#check-students").classList.toggle("active", dashboard.student_count > 0);
    const score = (state.health?.face_models_ready ? 60 : 0) + (dashboard.student_count > 0 ? 40 : 0);
    $("#readiness-score").textContent = score;
    $(".score-ring").style.setProperty("--score", `${score}%`);
    $("#readiness-title").textContent = score === 100 ? "Ready for attendance" : score === 60 ? "Add a person" : "Complete local setup";
    $("#readiness-copy").textContent = score === 100 ? "Models and registered face templates are available." : score === 60 ? "The recognition engine is ready for a people gallery." : "The recognition models must be installed.";
    const body = $("#recent-sessions-body");
    body.innerHTML = dashboard.recent_sessions.length ? dashboard.recent_sessions.map(session => `
      <tr><td><strong>${escapeHtml(session.title)}</strong><small>${escapeHtml(session.group_name || "No group")}</small></td>
      <td>${formatDate(session.session_date)}</td><td><span class="status-badge ${escapeHtml(session.status)}">${escapeHtml(session.status)}</span></td><td><strong>${session.attendee_count}</strong></td></tr>`).join("") : `<tr><td colspan="4"><small>No sessions have been created yet.</small></td></tr>`;
  } catch (error) { toast("Dashboard unavailable", error.message); }
}

function populateGroupSelects() {
  const options = `<option value="">Select a group</option>` + state.groups.map(group => `<option value="${group.id}">${escapeHtml(group.name)}</option>`).join("");
  ["#enrollment-group", "#session-group"].forEach(selector => {
    const select = $(selector);
    if (!select) return;
    const current = select.value;
    select.innerHTML = options;
    if (state.groups.some(group => String(group.id) === current)) select.value = current;
  });
}

async function loadGroups() {
  try {
    const result = await api("/api/groups");
    state.groups = result.groups;
    if (!state.groups.some(group => group.id === state.selectedGroupId)) {
      state.selectedGroupId = state.groups[0]?.id || null;
    }
    populateGroupSelects();
    renderGroups();
    await loadStudents(state.selectedGroupId);
  } catch (error) { toast("Groups unavailable", error.message); }
}

function renderGroups() {
  const grid = $("#groups-grid");
  if (!state.groups.length) {
    grid.innerHTML = `<button class="group-card" id="first-group-card"><span class="group-folder-icon"><svg><use href="#icon-plus"/></svg></span><span><strong>Create the first group</strong><small>Build a reusable attendance gallery.</small></span></button>`;
    $("#first-group-card").addEventListener("click", () => showGroupModal());
  } else {
    grid.innerHTML = state.groups.map(group => `<button class="group-card ${group.id === state.selectedGroupId ? "active" : ""}" data-group-id="${group.id}"><span class="group-folder-icon"><svg><use href="#icon-users"/></svg></span><span><strong>${escapeHtml(group.name)}</strong><small>${escapeHtml(group.description || "Reusable attendance group")}</small></span><span class="group-count">${group.people_count} ${group.people_count === 1 ? "person" : "people"}</span></button>`).join("");
    $$(".group-card", grid).forEach(card => card.addEventListener("click", () => selectGroup(Number(card.dataset.groupId))));
  }
  const selected = state.groups.find(group => group.id === state.selectedGroupId);
  $("#selected-group-name").textContent = selected?.name || "Choose a group";
  $("#selected-group-description").textContent = selected?.description || "Open a group folder to view its registered people.";
  $("#delete-group").classList.toggle("hidden", !selected || selected.is_demo);
}

async function selectGroup(groupId) {
  state.selectedGroupId = groupId;
  renderGroups();
  await loadStudents(groupId);
}

async function loadStudents(groupId = state.selectedGroupId) {
  try {
    if (!groupId) {
      state.students = [];
      renderStudents();
      return;
    }
    const result = await api(`/api/students?group_id=${groupId}`);
    state.students = result.students;
    renderStudents();
  } catch (error) { toast("People unavailable", error.message); }
}

function renderStudents(filter = "") {
  const query = filter.trim().toLowerCase();
  const students = state.students.filter(student => student.full_name.toLowerCase().includes(query));
  $("#student-count").textContent = `${state.students.length} ${state.students.length === 1 ? "person" : "people"}`;
  const body = $("#students-body");
  body.innerHTML = students.map(student => `
    <tr><td><div class="student-cell">${profileAvatar(student)}<div><strong>${escapeHtml(student.full_name)}</strong><small>${escapeHtml(student.role || "Member")}</small></div></div></td>
    <td><span class="status-badge">${student.template_count} templates</span></td><td>${formatDate(student.created_at)}</td>
    <td><button class="icon-button delete-student" data-id="${student.id}" data-name="${escapeHtml(student.full_name)}" aria-label="Delete person"><svg><use href="#icon-trash"/></svg></button></td></tr>`).join("");
  $("#students-empty").classList.toggle("visible", state.students.length === 0);
  body.closest(".table-wrap").classList.toggle("hidden", state.students.length === 0);
  $$(".delete-student", body).forEach(button => button.addEventListener("click", deleteStudent));
}

async function deleteStudent(event) {
  const button = event.currentTarget;
  if (!window.confirm(`Delete ${button.dataset.name}'s profile and face data? Their session results will remain in Records.`)) return;
  try {
    await api(`/api/students/${button.dataset.id}`, { method: "DELETE" });
    toast("Person deleted", `${button.dataset.name} was removed from the local gallery.`);
    await loadStudents(state.selectedGroupId);
    await loadGroups();
    loadDashboard();
  } catch (error) { toast("Could not delete person", error.message); }
}

async function loadSessions() {
  try {
    const result = await api("/api/sessions");
    state.sessions = result.sessions;
    const select = $("#session-select");
    const current = select.value;
    const available = state.sessions.filter(session => session.status !== "completed");
    select.innerHTML = `<option value="">Select a session</option>` + available.map(session => `<option value="${session.id}">${escapeHtml(session.title)} — ${escapeHtml(session.group_name || "No group")} (${escapeHtml(session.status)})</option>`).join("");
    if (available.some(session => String(session.id) === current)) select.value = current;
    $("#prepare-camera").disabled = !select.value;
    return state.sessions;
  } catch (error) { toast("Sessions unavailable", error.message); return []; }
}

function renderRecordsSessions() {
  const list = $("#records-session-list");
  if (!state.sessions.length) {
    list.innerHTML = `<div class="session-list-empty">No sessions have been created.</div>`;
    return;
  }
  list.innerHTML = state.sessions.map(session => `
    <button class="session-list-item ${state.selectedRecordSession === session.id ? "active" : ""}" data-id="${session.id}">
      <div><strong>${escapeHtml(session.title)}</strong><small>${escapeHtml(session.group_name || "No group")} · ${formatDate(session.session_date)} · ${escapeHtml(session.status)}</small></div><span>${session.attendee_count}</span>
    </button>`).join("");
  $$(".session-list-item", list).forEach(button => button.addEventListener("click", () => loadRecordDetail(Number(button.dataset.id))));
}

async function loadRecordDetail(sessionId) {
  try {
    const result = await api(`/api/sessions/${sessionId}/attendance`);
    state.selectedRecordSession = sessionId;
    renderRecordsSessions();
    $("#record-title").textContent = result.session.title;
    const finished = result.session.status === "completed";
    const present = result.results.filter(person => person.status === "present").length;
    const outstanding = result.results.length - present;
    $("#record-subtitle").textContent = `${result.session.group_name || "No group"} · ${formatDate(result.session.session_date)} · ${present} present · ${outstanding} ${finished ? "absent" : "not yet seen"}`;
    $("#record-exports").classList.remove("hidden");
    for (const [id, format] of [["export-records", "csv"], ["export-excel", "xlsx"], ["export-pdf", "pdf"]]) {
      document.getElementById(id).href = `/api/sessions/${sessionId}/export?format=${format}`;
    }
    $("#delete-session").classList.remove("hidden");
    $("#records-body").innerHTML = result.results.map(person => {
      const correction = person.status === "present" ? "absent" : "present";
      return `<tr><td><div class="student-cell">${profileAvatar(person)}<strong>${escapeHtml(person.full_name)}</strong></div></td>
        <td>${attendanceBadge(person.status)}</td><td>${formatTime(person.first_seen_at)}</td>
        <td>${escapeHtml(sourceNames[person.source] || "—")}</td>
        <td>${finished ? `<button type="button" class="btn secondary small correct-attendance" data-person="${person.student_id}" data-status="${correction}">Mark ${attendanceNames[correction]}</button>` : "—"}</td></tr>`;
    }).join("");
    $$(".correct-attendance").forEach(button => button.addEventListener("click", () => correctAttendance(sessionId, button)));
    $("#records-empty").classList.toggle("visible", result.results.length === 0);
    if (!result.results.length) {
      $("#records-empty h3").textContent = "No attendance records";
      $("#records-empty p").textContent = "No people were confirmed in this session.";
    }
  } catch (error) { toast("Record unavailable", error.message); }
}

const attendanceNames = { present: "Present", absent: "Absent", not_seen: "Not yet seen" };
const sourceNames = { camera: "Live", video: "Video", photo: "Photo", manual: "Manual", manual_unknown_match: "Manual" };

function attendanceBadge(status) {
  return `<span class="status-badge ${status}">${attendanceNames[status]}</span>`;
}

async function correctAttendance(sessionId, button) {
  button.disabled = true;
  try {
    await api(`/api/sessions/${sessionId}/attendance/correct`, { method: "POST", body: {
      student_id: Number(button.dataset.person), status: button.dataset.status,
    } });
    await loadSessions();
    if (state.selectedRecordSession === sessionId) await loadRecordDetail(sessionId);
    toast("Result updated");
  } catch (error) { toast("Could not update attendance", error.message); }
  finally { button.disabled = false; }
}

async function loadSettings() {
  try {
    state.settings = await api("/api/settings");
    $("#recognition-threshold").value = state.settings.recognition_threshold;
    $("#threshold-output").textContent = Number(state.settings.recognition_threshold).toFixed(2);
    $("#recognition-margin").value = state.settings.recognition_margin;
    $("#margin-output").textContent = Number(state.settings.recognition_margin).toFixed(2);
    $("#required-confirmations").value = state.settings.required_confirmations;
    $("#confirmation-window").value = state.settings.confirmation_window_seconds;
  } catch (error) { toast("Settings unavailable", error.message); }
}

function showGroupModal(target = null) {
  state.groupTarget = target;
  $("#group-form").reset();
  $("#group-form-error").textContent = "";
  openModal("group-modal");
  $('#group-form input[name="name"]').focus();
}

async function createGroup(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    const result = await api("/api/groups", { method: "POST", body: data });
    state.selectedGroupId = result.group.id;
    const target = state.groupTarget;
    closeModal("group-modal");
    await loadGroups();
    if (target) {
      const select = document.getElementById(target);
      select.value = result.group.id;
      select.focus();
    }
    toast("Group created", `${result.group.name} is ready for people and attendance.`);
  } catch (error) { $("#group-form-error").textContent = error.message; }
}

async function deleteSelectedGroup() {
  const group = state.groups.find(item => item.id === state.selectedGroupId);
  if (!group || group.is_demo) return;
  if (!window.confirm(`Delete ${group.name}? The group must have no people or attendance sessions.`)) return;
  try {
    await api(`/api/groups/${group.id}`, { method: "DELETE" });
    state.selectedGroupId = null;
    await loadGroups();
    toast("Group deleted", `${group.name} was removed.`);
  } catch (error) { toast("Could not delete group", error.message); }
}

function resetEnrollmentUI() {
  $("#enrollment-form").reset();
  $("#enrollment-form-error").textContent = "";
  $$(".enrollment-view").forEach(view => view.classList.remove("active"));
  $("#enrollment-details").classList.add("active");
  $$(".progress-step").forEach(step => step.classList.toggle("active", step.dataset.progress === "details"));
  $$(".progress-step").forEach(step => step.classList.remove("done"));
  state.enrollment.id = null;
  state.enrollment.index = 0;
  state.enrollment.active = false;
  $("#begin-capture").disabled = true;
  $("#begin-capture").textContent = "Waiting for camera";
  $(".pose-guide").classList.remove("accepted");
  updatePoseUI();
}

function showEnrollment(groupId = state.selectedGroupId) {
  if (!state.health?.face_models_ready) {
    toast("Face engine unavailable", state.health?.model_error || "The face models are not ready.");
    return;
  }
  resetEnrollmentUI();
  populateGroupSelects();
  if (groupId) $("#enrollment-group").value = groupId;
  $("#enrollment-group").disabled = false;
  $('[data-create-group-for="enrollment-group"]').disabled = false;
  openModal("enrollment-modal");
}

async function startEnrollment(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  data.group_id = form.elements.group_id.value;
  const submit = $("button[type=submit]", form);
  submit.disabled = true;
  data.consent = Boolean(form.elements.consent.checked);
  $("#enrollment-form-error").textContent = "";
  try {
    const result = await api("/api/enrollment/start", { method: "POST", body: data });
    if (!$("#enrollment-modal").classList.contains("open")) {
      await api("/api/enrollment/cancel", { method: "POST", body: { enrollment_id: result.enrollment_id } });
      return;
    }
    state.enrollment.id = result.enrollment_id;
    state.enrollment.poses = result.poses;
    state.enrollment.index = 0;
    $("#enrollment-details").classList.remove("active");
    $("#enrollment-capture-view").classList.add("active");
    const detailStep = $('[data-progress="details"]');
    detailStep.classList.remove("active"); detailStep.classList.add("done");
    $('[data-progress="capture"]').classList.add("active");
    await startEnrollmentCamera();
  } catch (error) { $("#enrollment-form-error").textContent = error.message; }
  finally { submit.disabled = false; }
}

async function startEnrollmentCamera() {
  const enrollmentId = state.enrollment.id;
  if (!enrollmentId) return;
  $("#begin-capture").disabled = true;
  $("#begin-capture").textContent = "Waiting for camera";
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" }, audio: false });
    if (enrollmentId !== state.enrollment.id) {
      stopStream(stream);
      return;
    }
    state.enrollment.stream = stream;
    const video = $("#enrollment-video");
    video.srcObject = state.enrollment.stream;
    await video.play();
    if (enrollmentId !== state.enrollment.id) return;
    $("#enrollment-status").textContent = "Follow the pose guide. Photos are captured automatically.";
    beginGuidedCapture();
  } catch (error) {
    if (enrollmentId !== state.enrollment.id) return;
    stopStream(state.enrollment.stream);
    state.enrollment.stream = null;
    $("#enrollment-status").textContent = "Camera access is required for enrollment";
    $("#begin-capture").textContent = "Retry camera";
    $("#begin-capture").disabled = false;
    toast("Camera unavailable", "Allow camera access in your browser and try again.");
  }
}

function updatePoseUI() {
  const pose = state.enrollment.poses[state.enrollment.index] || "frontal_01";
  $("#pose-title").textContent = poseCopy[pose][0];
  $("#pose-instruction").textContent = poseCopy[pose][1];
  $$(".pose-item").forEach((item, index) => {
    item.classList.toggle("active", index === state.enrollment.index);
    item.classList.toggle("done", index < state.enrollment.index);
  });
  const marker = $("#direction-marker");
  marker.className = "direction-marker";
  if (["left", "right", "up", "down"].includes(pose)) marker.classList.add(pose);
}

function captureFrame(video, canvas, maxWidth = 800, mirror = true) {
  if (!video.videoWidth || !video.videoHeight) throw new Error("The camera is not ready");
  const scale = Math.min(1, maxWidth / video.videoWidth);
  canvas.width = Math.round(video.videoWidth * scale);
  canvas.height = Math.round(video.videoHeight * scale);
  const context = canvas.getContext("2d", { alpha: false });
  if (mirror) {
    context.save();
    context.translate(canvas.width, 0);
    context.scale(-1, 1);
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    context.restore();
  } else {
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
  }
  return canvas.toDataURL("image/jpeg", .82);
}

function beginGuidedCapture() {
  if (!state.enrollment.stream || state.enrollment.active) return;
  state.enrollment.active = true;
  $("#begin-capture").disabled = true;
  $("#begin-capture").textContent = "Guided capture in progress";
  state.enrollment.timer = setTimeout(enrollmentCaptureLoop, 450);
}

async function enrollmentCaptureLoop() {
  if (!state.enrollment.active || !state.enrollment.id) return;
  if (state.enrollment.sending) {
    state.enrollment.timer = setTimeout(enrollmentCaptureLoop, 250);
    return;
  }
  state.enrollment.sending = true;
  const enrollmentId = state.enrollment.id;
  try {
    const pose = state.enrollment.poses[state.enrollment.index];
    const frame = captureFrame($("#enrollment-video"), $("#enrollment-canvas"));
    const result = await api("/api/enrollment/capture", { method: "POST", body: { enrollment_id: enrollmentId, pose, frame } });
    if (enrollmentId !== state.enrollment.id) return;
    $("#enrollment-status").textContent = result.message;
    if (result.quality) updateQuality(result.quality);
    if (result.accepted) {
      $(".pose-guide").classList.add("accepted");
      await new Promise(resolve => setTimeout(resolve, 600));
      if (enrollmentId !== state.enrollment.id) return;
      $(".pose-guide").classList.remove("accepted");
      state.enrollment.index += 1;
      updatePoseUI();
      if (state.enrollment.index >= state.enrollment.poses.length) {
        state.enrollment.active = false;
        await finishEnrollment();
        return;
      }
    }
  } catch (error) {
    if (enrollmentId === state.enrollment.id) $("#enrollment-status").textContent = error.message;
  } finally {
    state.enrollment.sending = false;
  }
  if (state.enrollment.active && enrollmentId === state.enrollment.id) {
    state.enrollment.timer = setTimeout(enrollmentCaptureLoop, 240);
  }
}

function updateQuality(quality) {
  const brightness = Math.max(10, Math.min(100, 100 - Math.abs(135 - quality.brightness) * .9));
  const sharpness = Math.max(8, Math.min(100, quality.sharpness / 1.4));
  $("#quality-light").style.width = `${brightness}%`;
  $("#quality-sharp").style.width = `${sharpness}%`;
}

async function finishEnrollment() {
  const enrollmentId = state.enrollment.id;
  if (!enrollmentId) return;
  $("#begin-capture").disabled = true;
  $("#enrollment-status").textContent = "Saving secure face templates";
  try {
    const result = await api("/api/enrollment/finish", { method: "POST", body: { enrollment_id: enrollmentId } });
    if (enrollmentId !== state.enrollment.id) return;
    stopStream(state.enrollment.stream);
    state.enrollment.stream = null;
    $("#enrollment-capture-view").classList.remove("active");
    $("#enrollment-complete").classList.add("active");
    $('[data-progress="capture"]').classList.remove("active"); $('[data-progress="capture"]').classList.add("done");
    $('[data-progress="complete"]').classList.add("active");
    $("#complete-copy").textContent = `${result.student.full_name} has seven local face templates and is ready for attendance.`;
    $("#enrollment-complete [data-close]").textContent = state.enrollment.reviewSessionId ? "Return to review" : "Return to group";
    state.enrollment.id = null;
    toast("Enrollment complete", `${result.student.full_name} is ready for recognition.`);
    await Promise.all([loadGroups(), loadDashboard()]);
  } catch (error) {
    if (enrollmentId !== state.enrollment.id) return;
    $("#enrollment-status").textContent = error.message;
    $("#begin-capture").textContent = "Retry saving";
    $("#begin-capture").disabled = false;
  }
}

async function cancelEnrollment() {
  clearTimeout(state.enrollment.timer);
  state.enrollment.active = false;
  stopStream(state.enrollment.stream);
  state.enrollment.stream = null;
  const enrollmentId = state.enrollment.id;
  state.enrollment.id = null;
  if (enrollmentId) {
    try { await api("/api/enrollment/cancel", { method: "POST", body: { enrollment_id: enrollmentId } }); } catch (_) { }
  }
}

function showSessionModal() {
  const form = $("#session-form");
  form.reset();
  populateGroupSelects();
  if (state.selectedGroupId) form.elements.group_id.value = state.selectedGroupId;
  form.elements.session_date.value = localDateInput();
  $("#session-form-error").textContent = "";
  openModal("session-modal");
}

async function createSession(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    const result = await api("/api/sessions", { method: "POST", body: data });
    closeModal("session-modal");
    await loadSessions();
    $("#session-select").value = result.session.id;
    $("#empty-session-group").classList.add("hidden");
    $("#prepare-camera").disabled = false;
    toast("Session created", result.session.title);
    if (state.route === "records") renderRecordsSessions();
  } catch (error) { $("#session-form-error").textContent = error.message; }
}

async function deleteSelectedSession() {
  const sessionId = state.selectedRecordSession;
  const session = state.sessions.find(item => item.id === sessionId);
  if (!session) return;
  if (!window.confirm(`Delete ${session.title}? Its attendance records will also be removed.`)) return;
  try {
    await api(`/api/sessions/${sessionId}`, { method: "DELETE" });
    state.selectedRecordSession = null;
    $("#record-title").textContent = "Select a session";
    $("#record-subtitle").textContent = "Attendance records will appear here.";
    $("#records-body").innerHTML = "";
    $("#record-exports").classList.add("hidden");
    $("#delete-session").classList.add("hidden");
    await loadSessions();
    renderRecordsSessions();
    toast("Session deleted", `${session.title} was removed.`);
  } catch (error) { toast("Could not delete session", error.message); }
}

function selectedAttendanceSource() {
  return $('input[name="attendance-source"]:checked')?.value || "camera";
}

function updateSourceSelection() {
  const source = selectedAttendanceSource();
  $$(".source-card").forEach(card => card.classList.toggle("active", card.querySelector("input").checked));
  const labels = { camera: "Start live camera", video: "Continue to video", photo: "Continue to photo" };
  $("#prepare-camera").childNodes[0].textContent = `${labels[source]} `;
}

async function prepareAttendance() {
  if (state.attendance.sessionId) return;
  const sessionId = Number($("#session-select").value);
  if (!sessionId) return;
  const selectedSession = state.sessions.find(session => session.id === sessionId);
  if (!selectedSession?.group_id) {
    toast("Group required", "Choose a session that belongs to a group.");
    return;
  }
  const startButton = $("#prepare-camera");
  startButton.disabled = true;
  try {
    const groupPeople = await api(`/api/students?group_id=${selectedSession.group_id}`);
    $("#empty-session-group").classList.toggle("hidden", groupPeople.students.length > 0);
    if (!groupPeople.students.length) return;
    const result = await api(`/api/sessions/${sessionId}/start`, { method: "POST", body: {} });
    state.attendance.roster = result.results;
    state.attendance.sessionId = sessionId;
    state.attendance.groupId = selectedSession.group_id;
    state.attendance.source = selectedAttendanceSource();
    $("#session-setup").classList.add("hidden");
    $("#camera-stage").classList.remove("hidden");
    $("#active-session-label").textContent = result.session.title;
    $("#live-indicator").classList.add("live");
    $("#live-indicator").innerHTML = `<span></span>${state.attendance.source === "camera" ? "Camera live" : "Session active"}`;
    renderAttendanceFeed(result.attendance);
    if (state.attendance.source === "camera") await startAttendanceCamera();
    else await setupMediaSource(state.attendance.source);
  } catch (error) { toast("Could not start attendance", error.message); }
  finally { startButton.disabled = !$("#session-select").value; }
}

async function startAttendanceCamera() {
  const sessionId = state.attendance.sessionId;
  try {
    $(".camera-surface").className = "camera-surface";
    $("#attendance-image").classList.add("hidden");
    $("#attendance-video").classList.remove("hidden");
    $("#media-actions").classList.add("hidden");
    $("#camera-placeholder").classList.remove("hidden");
    $("#camera-placeholder .camera-loader").classList.remove("hidden");
    $("#camera-placeholder strong").textContent = "Preparing the camera";
    $("#camera-placeholder span").textContent = "Allow camera access when your browser asks.";
    const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" }, audio: false });
    if (state.attendance.sessionId !== sessionId || state.attendance.ending) {
      stopStream(stream);
      return;
    }
    state.attendance.stream = stream;
    const video = $("#attendance-video");
    video.srcObject = state.attendance.stream;
    await video.play();
    if (state.attendance.stream !== stream || state.attendance.ending) return;
    $("#camera-placeholder").classList.add("hidden");
    $("#camera-status").textContent = "Scanning for enrolled faces";
    startAttendanceMotion(video);
  } catch (error) {
    if (state.attendance.sessionId !== sessionId || state.attendance.ending) return;
    stopStream(state.attendance.stream);
    state.attendance.stream = null;
    $("#camera-placeholder strong").textContent = "Camera access unavailable";
    $("#camera-placeholder span").textContent = "Allow camera access, then change session and try again.";
    toast("Camera unavailable", error.message);
  }
}

async function setupMediaSource(source) {
  const surface = $(".camera-surface");
  surface.className = `camera-surface ${source === "video" ? "recorded" : "photo"}`;
  $("#camera-placeholder").classList.remove("hidden");
  $("#camera-placeholder .camera-loader").classList.add("hidden");
  $("#attendance-video").classList.toggle("hidden", source !== "video");
  $("#attendance-image").classList.toggle("hidden", source !== "photo");
  const actions = $("#media-actions");
  actions.classList.remove("hidden");
  if (source === "video") {
    $("#camera-placeholder strong").textContent = "Choose a recorded video";
    $("#camera-placeholder span").textContent = "Frames will be processed through the same recognition pipeline.";
    actions.innerHTML = `<div class="media-action-head"><p>Record a new video, choose one from this computer, or reuse a saved group video.</p><button class="btn primary small" id="record-video">Record video</button><button class="btn secondary small" id="choose-video">Choose video</button></div><div class="media-library" id="media-library"></div>`;
    $("#record-video").addEventListener("click", startVideoRecording);
    $("#choose-video").addEventListener("click", () => $("#video-file-input").click());
  } else {
    $("#camera-placeholder strong").textContent = "Choose a photo";
    $("#camera-placeholder span").textContent = "One image can contain multiple registered people.";
    actions.innerHTML = `<div class="media-action-head"><p>Take a new photo, choose one from this computer, or reuse a saved group photo.</p><button class="btn primary small" id="take-photo">Take photo</button><button class="btn secondary small" id="choose-photo">Choose photo</button></div><div class="media-library" id="media-library"></div>`;
    $("#take-photo").addEventListener("click", startPhotoCapture);
    $("#choose-photo").addEventListener("click", () => $("#photo-file-input").click());
  }
  await refreshMediaLibrary(source);
}

function formatBytes(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

async function refreshMediaLibrary(kind) {
  const library = $("#media-library");
  if (!library || !state.attendance.groupId) return;
  try {
    const result = await api(`/api/media?group_id=${state.attendance.groupId}&kind=${kind}`);
    const mediaLabel = kind === "video" ? "videos" : "photos";
    const items = result.media.map(item => {
      const icon = kind === "video" ? "icon-camera" : "icon-users";
      const deleteButton = item.is_builtin
        ? ""
        : `<button class="icon-button delete-media" aria-label="Delete saved media"><svg><use href="#icon-trash"/></svg></button>`;
      return `<div class="media-item" data-media-id="${item.id}">
        <span class="media-item-icon"><svg><use href="#${icon}"/></svg></span>
        <span><strong>${escapeHtml(item.name)}</strong><small>${formatBytes(item.size_bytes)} · Saved locally</small></span>
        <button class="btn secondary use-media" data-url="${escapeHtml(item.url)}" data-name="${escapeHtml(item.name)}">Use</button>
        ${deleteButton}
      </div>`;
    }).join("");
    library.innerHTML = `<div class="media-library-title"><strong>Saved ${mediaLabel}</strong><small>${result.media.length} available</small></div>`
      + (items || `<p>No saved ${mediaLabel} yet.</p>`);
    $$(".use-media", library).forEach(button => button.addEventListener("click", () => {
      if (kind === "video") loadAttendanceVideo(button.dataset.url, button.dataset.name);
      else processAttendancePhotoSource(button.dataset.url, button.dataset.name);
    }));
    $$(".delete-media", library).forEach(button => button.addEventListener("click", deleteSavedMedia));
  } catch (error) { library.innerHTML = `<p>${escapeHtml(error.message)}</p>`; }
}

async function uploadMedia(file, kind, name = file.name) {
  const response = await fetch("/api/media/upload", {
    method: "POST",
    headers: {
      "Content-Type": file.type || (kind === "video" ? "video/webm" : "image/jpeg"),
      "X-Group-Id": String(state.attendance.groupId),
      "X-Media-Kind": kind,
      "X-File-Name": encodeURIComponent(name),
    },
    body: file,
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Media could not be saved");
  return payload.media;
}

async function deleteSavedMedia(event) {
  const item = event.currentTarget.closest(".media-item");
  if (!window.confirm("Delete this saved media file?")) return;
  try {
    await api(`/api/media/${item.dataset.mediaId}`, { method: "DELETE" });
    await refreshMediaLibrary(state.attendance.source);
    toast("Saved media deleted");
  } catch (error) { toast("Could not delete media", error.message); }
}

async function startVideoRecording() {
  try {
    stopAttendanceMotion();
    const currentVideo = $("#attendance-video");
    currentVideo.pause();
    currentVideo.srcObject = null;
    currentVideo.removeAttribute("src");
    currentVideo.load();
    state.attendance.recordingStream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" }, audio: false });
    const video = currentVideo;
    $(".camera-surface").className = "camera-surface";
    $("#attendance-image").classList.add("hidden");
    video.classList.remove("hidden");
    video.src = "";
    video.srcObject = state.attendance.recordingStream;
    await video.play();
    $("#camera-placeholder").classList.add("hidden");
    state.attendance.recordedChunks = [];
    const mimeType = MediaRecorder.isTypeSupported("video/webm;codecs=vp9") ? "video/webm;codecs=vp9" : "video/webm";
    state.attendance.recorder = new MediaRecorder(state.attendance.recordingStream, { mimeType });
    state.attendance.recorder.ondataavailable = event => { if (event.data.size) state.attendance.recordedChunks.push(event.data); };
    state.attendance.recorder.onstop = finishVideoRecording;
    state.attendance.recorder.start(500);
    $("#media-actions .media-action-head").innerHTML = `<span class="recording-indicator">Recording video</span><button class="btn primary small" id="stop-recording">Stop and save</button>`;
    $("#stop-recording").addEventListener("click", () => state.attendance.recorder?.stop());
    $("#camera-status").textContent = "Recording a new group video";
  } catch (error) {
    stopStream(state.attendance.recordingStream);
    state.attendance.recordingStream = null;
    state.attendance.recorder = null;
    toast("Video recording unavailable", error.message);
    await setupMediaSource("video");
  }
}

async function finishVideoRecording() {
  const blob = new Blob(state.attendance.recordedChunks, { type: state.attendance.recorder?.mimeType || "video/webm" });
  stopStream(state.attendance.recordingStream);
  state.attendance.recordingStream = null;
  state.attendance.recorder = null;
  try {
    const name = `Recorded video ${new Date().toLocaleString("en").replaceAll("/", "-").replaceAll(":", ".")}.webm`;
    const asset = await uploadMedia(blob, "video", name);
    await setupMediaSource("video");
    await loadAttendanceVideo(asset.url, asset.name);
    toast("Video saved", `${asset.name} was added to this group.`);
  } catch (error) { toast("Video could not be saved", error.message); await setupMediaSource("video"); }
}

async function startPhotoCapture() {
  try {
    state.attendance.recordingStream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" }, audio: false });
    const video = $("#attendance-video");
    $(".camera-surface").className = "camera-surface";
    $("#attendance-image").classList.add("hidden");
    video.classList.remove("hidden");
    video.src = "";
    video.srcObject = state.attendance.recordingStream;
    await video.play();
    $("#camera-placeholder").classList.add("hidden");
    $("#media-actions .media-action-head").innerHTML = `<p>Frame everyone clearly, then capture the photo.</p><button class="btn primary small" id="capture-photo">Capture and save</button><button class="btn secondary small" id="cancel-photo">Cancel</button>`;
    $("#capture-photo").addEventListener("click", captureAndSavePhoto);
    $("#cancel-photo").addEventListener("click", () => { stopStream(state.attendance.recordingStream); state.attendance.recordingStream = null; setupMediaSource("photo"); });
    $("#camera-status").textContent = "Frame the group and capture a photo";
  } catch (error) {
    stopStream(state.attendance.recordingStream);
    state.attendance.recordingStream = null;
    toast("Camera unavailable", error.message);
    await setupMediaSource("photo");
  }
}

async function captureAndSavePhoto() {
  try {
    const dataUrl = captureFrame($("#attendance-video"), $("#attendance-capture"), 1400, true);
    const blob = await (await fetch(dataUrl)).blob();
    stopStream(state.attendance.recordingStream);
    state.attendance.recordingStream = null;
    const name = `Captured photo ${new Date().toLocaleString("en").replaceAll("/", "-").replaceAll(":", ".")}.jpg`;
    const asset = await uploadMedia(blob, "photo", name);
    await setupMediaSource("photo");
    await processAttendancePhotoSource(asset.url, asset.name);
    toast("Photo saved", `${asset.name} was added to this group.`);
  } catch (error) { toast("Photo could not be saved", error.message); }
}

async function loadAttendanceVideo(url, label) {
  if (!state.attendance.sessionId || state.attendance.ending || state.attendance.recorder) return;
  stopAttendanceMotion();
  const video = $("#attendance-video");
  video.pause();
  video.srcObject = null;
  video.src = url;
  video.muted = true;
  $(".camera-surface").className = "camera-surface recorded buffered";
  $("#camera-placeholder").classList.remove("hidden");
  $("#camera-placeholder strong").textContent = "Preparing video";
  $("#camera-placeholder span").textContent = "Syncing face boxes with playback.";
  $("#camera-status").textContent = `Preparing ${label}`;
  const motion = startAttendanceMotion(video, $("#attendance-preview"));
  try {
    await video.play();
    if (state.attendance.motion !== motion) return;
    $("#toggle-playback").classList.remove("hidden");
    $("#toggle-playback").textContent = "Pause video";
  } catch (error) {
    if (state.attendance.motion !== motion) return;
    stopAttendanceMotion();
    await setupMediaSource("video");
    toast("Video could not start", error.message);
  }
}

function captureImage(image, canvas, maxWidth = 1200) {
  if (!image.naturalWidth || !image.naturalHeight) throw new Error("The photo is not ready");
  const scale = Math.min(1, maxWidth / image.naturalWidth);
  canvas.width = Math.round(image.naturalWidth * scale);
  canvas.height = Math.round(image.naturalHeight * scale);
  canvas.getContext("2d", { alpha: false }).drawImage(image, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", .88);
}

async function processAttendancePhotoSource(url, label) {
  if (!url || !state.attendance.sessionId) return;
  stopStream(state.attendance.recordingStream);
  state.attendance.recordingStream = null;
  const video = $("#attendance-video");
  video.pause();
  video.srcObject = null;
  video.classList.add("hidden");
  $(".camera-surface").className = "camera-surface photo";
  const image = $("#attendance-image");
  image.classList.remove("hidden");
  try {
    image.src = url;
    await image.decode();
    $("#camera-placeholder").classList.add("hidden");
    $("#camera-status").textContent = "Processing selected photo";
    const canvas = $("#attendance-capture");
    const frame = captureImage(image, canvas);
    const result = await api("/api/recognize", { method: "POST", body: { session_id: state.attendance.sessionId, source: "photo", frame } });
    drawRecognition(result.faces, canvas.width, canvas.height);
    renderAttendanceFeed(result.attendance);
    $("#fps-label").textContent = `${result.faces.length} face${result.faces.length === 1 ? "" : "s"}`;
    $("#camera-status").textContent = `${label} processed. Choose another photo or end the session.`;
    result.events.forEach(event => toast("Attendance recorded", `${event.record.full_name} was confirmed.`));
  } catch (error) {
    $("#camera-status").textContent = error.message;
    toast("Photo processing failed", error.message);
  }
}

function startAttendanceMotion(video, preview = null) {
  const motion = new AttendanceMotion(video, preview, recognizeMotionFrame, faces => {
    if (preview) $("#camera-placeholder").classList.add("hidden");
    const width = Math.min(720, video.videoWidth);
    const height = Math.round(video.videoHeight * width / video.videoWidth);
    drawRecognition(faces.map(face => ({
      ...face,
      box: { x: face.box.x * width, y: face.box.y * height, width: face.box.width * width, height: face.box.height * height },
    })), width, height);
    $("#fps-label").textContent = `${faces.length} face${faces.length === 1 ? "" : "s"}`;
  }, () => {
    $("#camera-status").textContent = "Video scan complete. End the session to review results.";
    $("#toggle-playback").classList.add("hidden");
  });
  state.attendance.motion = motion;
  return motion;
}

function stopAttendanceMotion() {
  state.attendance.motion?.stop();
  state.attendance.motion = null;
  $(".camera-surface").classList.remove("buffered");
  $("#toggle-playback").classList.add("hidden");
  $("#fps-label").textContent = "0 faces";
  const overlay = $("#attendance-overlay");
  overlay.getContext("2d").clearRect(0, 0, overlay.width, overlay.height);
  const preview = $("#attendance-preview");
  preview.getContext("2d").clearRect(0, 0, preview.width, preview.height);
}

async function recognizeMotionFrame(motion, sample) {
  if (state.attendance.recognitionRequest) return;
  try {
    const { sessionId, source } = state.attendance;
    const canvas = $("#attendance-capture");
    const frame = captureFrame(motion.video, canvas, source === "video" ? 960 : 720, source === "camera");
    const { width, height } = canvas;
    state.attendance.recognitionRequest = api("/api/recognize", { method: "POST", body: {
      session_id: sessionId,
      source,
      media_timestamp: source === "video" ? sample.time : null,
      frame,
    } });
    const result = await state.attendance.recognitionRequest;
    if (state.attendance.motion !== motion) return;
    motion.accept(sample, result.faces, width, height);
    renderAttendanceFeed(result.attendance);
    $("#camera-status").textContent = result.faces.length ? "Verifying identities across frames" : "Scanning for enrolled faces";
    result.events.forEach(event => {
      if (event.type === "attendance_recorded") toast("Attendance recorded", `${event.record.full_name} was confirmed.`);
    });
  } catch (error) {
    if (state.attendance.motion === motion) $("#camera-status").textContent = error.message;
  } finally {
    state.attendance.recognitionRequest = null;
  }
}

function drawRecognition(faces, width, height) {
  const canvas = $("#attendance-overlay");
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, width, height);
  context.lineWidth = Math.max(2, width / 360);
  context.font = `700 ${Math.max(12, width / 65)}px Inter, sans-serif`;
  faces.forEach(face => {
    const { x, y, width: boxWidth, height: boxHeight } = face.box;
    const matched = face.status === "matched";
    const confirmed = matched && (state.attendance.present.has(face.student_id) || face.attendance_status);
    context.strokeStyle = !matched ? "#ff6476" : confirmed ? "#59ed9e" : "#ffdb64";
    context.shadowColor = context.strokeStyle;
    context.shadowBlur = 10;
    context.strokeRect(x, y, boxWidth, boxHeight);
    context.shadowBlur = 0;
    const status = confirmed ? "Present" : "Verifying";
    const progress = matched && !confirmed && face.required_confirmations ? ` ${face.confirmation_count}/${face.required_confirmations}` : "";
    const label = matched ? `${face.label} · ${status}${progress}` : face.label;
    const measure = context.measureText(label).width;
    const labelY = Math.max(0, y - 30);
    context.fillStyle = "rgba(42,6,63,.88)";
    context.fillRect(x, labelY, measure + 22, 30);
    context.fillStyle = "#ffffff";
    context.fillText(label, x + 11, labelY + 20);
  });
}

function renderAttendanceFeed(records) {
  const present = new Map(records.map(person => [person.student_id, person]));
  state.attendance.present = new Set(present.keys());
  const pending = state.attendance.roster.filter(person => !present.has(person.student_id));
  $("#live-count").textContent = `${present.size} / ${present.size + pending.length}`;
  const feed = $("#attendance-feed");
  if (!records.length && !pending.length) {
    feed.innerHTML = `<div class="feed-empty"><div class="pulse-mark"></div><strong>Ready to recognize</strong><p>Confirmed people will appear here.</p></div>`;
    return;
  }
  feed.innerHTML = [...present.values(), ...pending].map(person => {
    const seen = present.has(person.student_id);
    return `<div class="feed-item">${profileAvatar(person)}<div><strong>${escapeHtml(person.full_name)}</strong>
      ${seen ? `<small>${formatTime(person.first_seen_at)}</small>` : ""}</div>${attendanceBadge(seen ? "present" : "not_seen")}</div>`;
  }).join("");
}

async function endAttendance(changeOnly = false) {
  if (state.attendance.ending) return;
  state.attendance.ending = true;
  const sessionId = state.attendance.sessionId;
  stopAttendanceMotion();
  stopStream(state.attendance.stream);
  state.attendance.stream = null;
  if (state.attendance.recorder?.state === "recording") {
    state.attendance.recorder.onstop = null;
    state.attendance.recorder.stop();
  }
  state.attendance.recorder = null;
  state.attendance.recordedChunks = [];
  stopStream(state.attendance.recordingStream);
  state.attendance.recordingStream = null;
  const attendanceVideo = $("#attendance-video");
  attendanceVideo.pause();
  attendanceVideo.srcObject = null;
  attendanceVideo.removeAttribute("src");
  attendanceVideo.load();
  await state.attendance.recognitionRequest?.catch(() => {});
  if (sessionId) {
    try {
      await api(`/api/sessions/${sessionId}/stop`, { method: "POST", body: {} });
    } catch (error) {
      state.attendance.ending = false;
      toast("Session update failed", `${error.message}. Try ending the session again.`);
      return;
    }
  }
  state.attendance.sessionId = null;
  state.attendance.groupId = null;
  state.attendance.roster = [];
  renderAttendanceFeed([]);
  state.attendance.ending = false;
  $("#camera-stage").classList.add("hidden");
  $("#session-setup").classList.remove("hidden");
  $("#camera-placeholder").classList.remove("hidden");
  $("#live-indicator").classList.remove("live");
  $("#live-indicator").innerHTML = "<span></span>Session idle";
  $("#media-actions").classList.add("hidden");
  $("#toggle-playback").classList.add("hidden");
  $("#attendance-image").removeAttribute("src");
  $("#attendance-overlay").getContext("2d").clearRect(0, 0, $("#attendance-overlay").width, $("#attendance-overlay").height);
  await Promise.all([loadSessions(), loadDashboard()]);
  if (!changeOnly) {
    toast("Session completed", "Attendance records are ready to review and export.");
    if (sessionId) {
      navigate("records");
      await loadRecordDetail(sessionId);
    }
    await reviewUnknowns(sessionId);
  }
}

async function reviewUnknowns(sessionId) {
  if (!sessionId) return;
  try {
    const session = state.sessions.find(item => item.id === sessionId);
    const [result, peopleResult] = await Promise.all([
      api(`/api/sessions/${sessionId}/unknowns`),
      session?.group_id ? api(`/api/students?group_id=${session.group_id}`) : Promise.resolve({ students: [] }),
    ]);
    if (!result.unknowns.length) return;
    renderUnknownReview(result.unknowns, peopleResult.students, session);
    openModal("unknown-review-modal");
  } catch (error) { toast("Unknown review unavailable", error.message); }
}

function renderUnknownReview(unknowns, people = [], session = null) {
  const list = $("#unknown-review-list");
  if (!unknowns.length) {
    list.innerHTML = `<div class="unknown-empty">Every temporary identity has been reviewed.</div>`;
    return;
  }
  const studentOptions = people.map(student => `<option value="${student.id}">${escapeHtml(student.full_name)}</option>`).join("");
  list.innerHTML = unknowns.map(item => `
    <article class="unknown-card" data-track-id="${item.id}">
      ${item.sample_image ? `<img src="${escapeHtml(item.sample_image)}" alt="${escapeHtml(item.label)}">` : `<div class="unknown-thumb"></div>`}
      <div><strong>${escapeHtml(item.label)}</strong><small>${item.hit_count} sightings · ${item.sample_count} review samples</small><small>${item.media_timestamp != null ? `Video time ${Number(item.media_timestamp).toFixed(1)} s` : escapeHtml(item.source)}</small></div>
      <select aria-label="Match to enrolled person"><option value="">Select an existing person</option>${studentOptions}</select>
      <div class="unknown-actions"><button class="btn secondary unknown-match">Match</button><button class="btn secondary unknown-register" ${session?.group_id ? "" : "disabled"}>Enroll with camera</button><button class="btn secondary unknown-ignore">Ignore</button></div>
    </article>`).join("");
  $$(".unknown-match", list).forEach(button => button.addEventListener("click", matchUnknown));
  $$(".unknown-ignore", list).forEach(button => button.addEventListener("click", ignoreUnknown));
  $$(".unknown-register", list).forEach(button => button.addEventListener("click", () => {
    showEnrollment(session.group_id);
    if (!$("#enrollment-modal").classList.contains("open")) return;
    state.enrollment.reviewSessionId = session.id;
    $("#enrollment-group").disabled = true;
    $('[data-create-group-for="enrollment-group"]').disabled = true;
    closeModal("unknown-review-modal");
  }));
}

function removeUnknownCard(card) {
  card.remove();
  if (!$(".unknown-card", $("#unknown-review-list"))) {
    renderUnknownReview([], []);
    setTimeout(() => closeModal("unknown-review-modal"), 800);
  }
}

async function matchUnknown(event) {
  const card = event.currentTarget.closest(".unknown-card");
  const studentId = Number($("select", card).value);
  if (!studentId) { toast("Select a person", "Choose an enrolled identity before matching."); return; }
  try {
    const result = await api(`/api/unknowns/${card.dataset.trackId}/match`, { method: "POST", body: { student_id: studentId } });
    toast("Unknown matched", `${result.record.full_name} was marked present.`);
    removeUnknownCard(card);
    if (state.selectedRecordSession) {
      await loadSessions();
      await loadRecordDetail(state.selectedRecordSession);
    }
  } catch (error) { toast("Could not match identity", error.message); }
}

async function ignoreUnknown(event) {
  const card = event.currentTarget.closest(".unknown-card");
  try {
    await api(`/api/unknowns/${card.dataset.trackId}/ignore`, { method: "POST", body: {} });
    removeUnknownCard(card);
  } catch (error) { toast("Could not ignore identity", error.message); }
}

function stopStream(stream) {
  if (stream) stream.getTracks().forEach(track => track.stop());
}

async function saveSettings(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  data.recognition_threshold = Number(data.recognition_threshold);
  data.recognition_margin = Number(data.recognition_margin);
  data.required_confirmations = Number(data.required_confirmations);
  data.confirmation_window_seconds = Number(data.confirmation_window_seconds);
  try {
    state.settings = await api("/api/settings", { method: "POST", body: data });
    toast("Settings saved", "The recognition policy is active for the next camera frame.");
  } catch (error) { toast("Could not save settings", error.message); }
}

async function resetApp() {
  if (state.attendance.sessionId || state.enrollment.id) {
    toast("Finish the active session or enrollment before resetting.");
    return;
  }
  if (!window.confirm("Reset Violet Attend? This permanently removes added people, groups, saved media, and all attendance history. The included Volleyball Team and video will remain.")) return;
  const button = $("#reset-app");
  button.disabled = true;
  try {
    const result = await api("/api/reset", { method: "POST", body: { confirm: "RESET" } });
    state.selectedGroupId = null;
    state.selectedRecordSession = null;
    $("#record-title").textContent = "Select a session";
    $("#record-subtitle").textContent = "Attendance records will appear here.";
    $("#records-body").innerHTML = "";
    $("#record-exports").classList.add("hidden");
    $("#delete-session").classList.add("hidden");
    $("#empty-session-group").classList.add("hidden");
    await Promise.all([loadGroups(), loadSessions(), loadSettings()]);
    navigate("dashboard");
    toast("Reset complete", result.warnings.length ? result.warnings.join(" · ") : "The included Volleyball Team is ready.");
  } catch (error) { toast("Reset failed", error.message); }
  finally { button.disabled = false; }
}

function bindEvents() {
  $$('[data-route]').forEach(element => element.addEventListener("click", () => navigate(element.dataset.route)));
  $("#mobile-menu").addEventListener("click", () => $(".sidebar").classList.toggle("open"));
  $("#add-group").addEventListener("click", () => showGroupModal());
  $$('[data-create-group-for]').forEach(button => button.addEventListener("click", () => showGroupModal(button.dataset.createGroupFor)));
  $("#group-form").addEventListener("submit", createGroup);
  $("#delete-group").addEventListener("click", deleteSelectedGroup);
  ["#add-student", "#empty-add-student", "#dashboard-add-student"].forEach(selector => $(selector).addEventListener("click", () => showEnrollment()));
  $("#student-search").addEventListener("input", event => renderStudents(event.target.value));
  $("#enrollment-form").addEventListener("submit", startEnrollment);
  $("#begin-capture").addEventListener("click", () => {
    if (state.enrollment.index === state.enrollment.poses.length) finishEnrollment();
    else startEnrollmentCamera();
  });
  $("#cancel-enrollment").addEventListener("click", () => closeModal("enrollment-modal"));
  ["#open-session-modal", "#records-new-session"].forEach(selector => $(selector).addEventListener("click", showSessionModal));
  $("#session-form").addEventListener("submit", createSession);
  $("#session-select").addEventListener("change", event => {
    $("#prepare-camera").disabled = !event.target.value;
    $("#empty-session-group").classList.add("hidden");
  });
  $("#add-session-person").addEventListener("click", () => {
    const session = state.sessions.find(item => String(item.id) === $("#session-select").value);
    if (session) showEnrollment(session.group_id);
  });
  $$('input[name="attendance-source"]').forEach(input => input.addEventListener("change", updateSourceSelection));
  $("#prepare-camera").addEventListener("click", prepareAttendance);
  $("#video-file-input").addEventListener("change", event => {
    const file = event.target.files?.[0];
    if (file) uploadMedia(file, "video").then(async asset => {
      await refreshMediaLibrary("video");
      await loadAttendanceVideo(asset.url, asset.name);
      toast("Video saved", `${asset.name} was added to this group.`);
    }).catch(error => toast("Video could not be saved", error.message));
    event.target.value = "";
  });
  $("#photo-file-input").addEventListener("change", event => {
    const file = event.target.files?.[0];
    if (file) uploadMedia(file, "photo").then(async asset => {
      await refreshMediaLibrary("photo");
      await processAttendancePhotoSource(asset.url, asset.name);
      toast("Photo saved", `${asset.name} was added to this group.`);
    }).catch(error => toast("Photo could not be saved", error.message));
    event.target.value = "";
  });
  $("#toggle-playback").addEventListener("click", async () => {
    const video = $("#attendance-video");
    if (video.ended) return;
    if (video.paused) {
      try {
        await video.play();
        $("#toggle-playback").textContent = "Pause video";
      } catch (error) { toast("Video could not resume", error.message); }
    } else {
      video.pause();
      $("#toggle-playback").textContent = "Resume video";
    }
  });
  $("#stop-attendance").addEventListener("click", () => endAttendance(false));
  $("#reset-camera").addEventListener("click", () => endAttendance(true));
  $("#delete-session").addEventListener("click", deleteSelectedSession);
  $("#settings-form").addEventListener("submit", saveSettings);
  $("#reset-app").addEventListener("click", resetApp);
  $("#recognition-threshold").addEventListener("input", event => { $("#threshold-output").textContent = Number(event.target.value).toFixed(2); });
  $("#recognition-margin").addEventListener("input", event => { $("#margin-output").textContent = Number(event.target.value).toFixed(2); });
  $$('[data-close]').forEach(button => button.addEventListener("click", () => closeModal(button.dataset.close)));
  $$(".modal-backdrop").forEach(backdrop => backdrop.addEventListener("mousedown", event => { if (event.target === backdrop) closeModal(backdrop.id); }));
  document.addEventListener("keydown", event => { if (event.key === "Escape") { const modal = $(".modal-backdrop.open"); if (modal) closeModal(modal.id); } });
  window.addEventListener("beforeunload", () => {
    stopStream(state.enrollment.stream);
    stopStream(state.attendance.stream);
    stopStream(state.attendance.recordingStream);
    state.attendance.motion?.stop();
  });
}

async function init() {
  $("#current-date").textContent = new Intl.DateTimeFormat("en", { weekday: "long", day: "2-digit", month: "long" }).format(new Date());
  $("#session-form").elements.session_date.value = localDateInput();
  bindEvents();
  updateSourceSelection();
  await Promise.all([loadHealth(), loadGroups(), loadSessions(), loadSettings()]);
  await loadDashboard();
  const requestedRoute = new URLSearchParams(window.location.search).get("page");
  if (["students", "attendance", "records", "settings"].includes(requestedRoute)) navigate(requestedRoute);
}

document.addEventListener("DOMContentLoaded", init);
