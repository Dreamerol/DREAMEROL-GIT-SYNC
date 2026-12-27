// The page only shows the state of the local server and sends the user's choices.

const $ = (id) => document.getElementById(id);
const LABELS = {
    "up-to-date": "UP TO DATE",
    ready: "READY TO SYNC",
    unsyncable: "UNSYNCABLE",
    error: "NOT CHECKED",
    pending: "CHECKING",
    waiting: "PENDING UPSTREAM",
};
const ROW_CLASSES = {
    "up-to-date": "is-up-to-date",
    ready: "is-behind",
    unsyncable: "is-ahead",
    error: "is-unverified",
    pending: "is-checking",
    waiting: "is-pending",
};
// The order of the list; inside each group the order of the server stays.
const ORDER = ["ready", "waiting", "up-to-date", "unsyncable", "pending", "error"];
const RUNNING_MS = 500;
const IDLE_MS = 4000;

let state = null;
let selected = new Set();
let filter = "all";
let shown = "";
let ownMessage = null; // An answer to the user's last click; the next job replaces it.
let sending = false;
let offline = false;
let timer = 0;
let version = 0;

function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function link(url, text, className) {
    const node = make(url ? "a" : "span", className, text);
    if (url) {
        node.href = url;
        node.target = "_blank";
        node.rel = "noopener noreferrer";
    }
    return node;
}

const when = (iso) => (iso ? new Date(iso).toLocaleString() : "never");
// Today only the hour, so that an older result always shows its date.
function lastChecked(iso) {
    if (!iso) return "NOT COMPLETE YET";
    const time = new Date(iso);
    const hour = time.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return time.toDateString() === new Date().toDateString() ? hour : `${time.toLocaleDateString()} ${hour}`;
}
const forks = (number) => `${number} fork${number === 1 ? "" : "s"}`;
const sources = () => [
    ...state.accounts.map((value) => ({ kind: "account", value })),
    ...state.folders.map((value) => ({ kind: "folder", value })),
];
// Nothing is known yet, so a zero would be wrong.
const waiting = () => !state.repos.length && !!state.continues_at;
const ready = () => (state ? state.repos.filter((repo) => repo.status === "ready" && !repo.old) : []);
const chosen = () => ready().filter((repo) => selected.has(repo.id));
// Another account can be chosen during a check, but not during a sync.
const syncing = () => !state || (!!state.job && state.job.kind === "sync") || sending || offline;
const locked = () => !state || !!state.job || sending || offline;

async function request(path, body) {
    const options = body
        ? { method: "POST", headers: { "Content-Type": "application/json", "X-Dreamerol": "1" }, body: JSON.stringify(body) }
        : {};
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "The request failed.");
    return data;
}

async function send(path, body = {}, meanwhile = null) {
    sending = true;
    ownMessage = meanwhile;
    render();
    try {
        state = await request(path, body);
        ownMessage = null;
        return true;
    } catch (error) {
        const text = error instanceof TypeError ? "The app does not answer." : error.message;
        ownMessage = { tone: "error", text };
        return false;
    } finally {
        sending = false;
        render();
        schedule();
    }
}

async function load() {
    try {
        const next = await request("/api/state");
        offline = false;
        version = version || next.version;
        // After an update of the app an open page would stay old; never in the middle of something.
        const quiet = !sending && !next.job && $("sync-confirm-modal").hidden && !$("first-step-text").value;
        if (next.version !== version && quiet) return location.reload();
        if (!sending) {
            // The chosen forks stay marked until their sync ends.
            if (state && state.job && state.job.kind === "sync" && !next.job) selected.clear();
            state = next;
        }
    } catch {
        offline = true;
    }
    render();
    schedule();
}

function schedule() {
    clearTimeout(timer);
    timer = setTimeout(load, state && state.job ? RUNNING_MS : IDLE_MS);
}

function render() {
    // Rebuild only after a change, so that focus and text selection stay.
    const now = JSON.stringify([state, [...selected], filter, $("repo-search").value, ownMessage, sending, offline]);
    if (now === shown) return;
    shown = now;
    renderMessage();
    if (!state) return;
    const known = new Set(state.repos.map((repo) => repo.id));
    selected = new Set([...selected].filter((id) => known.has(id)));
    renderProgress();
    renderNumbers();
    renderSource();
    renderKnownAccounts();
    renderRows();
    renderButtons();
    renderHistory();
}

function renderMessage() {
    let message = { tone: "loading", text: "Loading..." };
    if (offline) message = { tone: "error", text: "The app does not answer. Start it again with: python start.py" };
    else if (ownMessage) message = ownMessage;
    else if (state && state.job) {
        message = { tone: "loading", text: state.job.kind === "sync" ? "Sync is running. Keep the app open." : "Checking your forks..." };
    } else if (state) message = sources().length ? state.notice : { tone: "", text: "" };
    const node = $("status-message");
    node.hidden = !message.text;
    node.className = `status-message${message.tone ? ` is-${message.tone}` : ""}`;
    if (node.textContent !== message.text) node.textContent = message.text;
}

function renderProgress() {
    const job = state.job;
    $("progress").hidden = !job;
    if (!job) return;
    $("progress").classList.toggle("sync-panel", job.kind === "sync");
    $("progress-label").textContent = job.kind === "sync" ? "Synchronizing..." : "Checking repositories...";
    $("progress-count").textContent = `${job.done} / ${job.total}`;
    $("progress-current").textContent = job.current;
}

function renderNumbers() {
    const count = (status) => state.repos.filter((repo) => repo.status === status).length;
    const numbers = {
        total: state.repos.length,
        "up-to-date": count("up-to-date"),
        "to-be-synced": count("ready"),
        unsyncable: count("unsyncable"),
    };
    for (const [name, number] of Object.entries(numbers)) {
        const checked = name === "total" ? number - count("error") - count("pending") - count("waiting") : number;
        $(`stat-${name}`).textContent = waiting() ? "–" : number;
        $(`summary-${name}`).textContent = waiting() ? "–" : checked;
    }
    const old = state.repos.some((repo) => repo.old);
    $("summary-status").textContent = state.job ? "Working..." : old ? "These results are not checked again yet." : "Checked against the servers of your forks.";
    $("last-check").hidden = !state.repos.length && !state.continues_at;
    $("last-check").classList.toggle("is-old", old);
    $("last-check-time").textContent = `LAST CHECKED: ${lastChecked(state.checked_at)}`;
    $("retrying").hidden = !state.continues_at;
    $("retrying").textContent = `RETRYING AUTOMATICALLY AT ${state.continues_at}`;
    const failed = count("error");
    $("summary-attention").hidden = !failed;
    $("summary-attention").textContent = `${forks(failed)} could not be checked. The reason is in the list.`;
    $("ahead-note").hidden = !numbers.unsyncable;
    $("ahead-note").textContent = "UNSYNCABLE forks are never changed. The reason is in the list.";
}

function renderSource() {
    const [source] = sources();
    $("first-step").hidden = !!source;
    document.querySelector("main").classList.toggle("is-empty", !source);
    $("source-name").hidden = !source;
    $("source-name").textContent = source ? source.value : "";
    if (source && source.kind === "account") $("source-name").href = `https://github.com/${source.value}`;
    else $("source-name").removeAttribute("href");
    const picture = source && source.kind === "account" ? `/avatar?of=${encodeURIComponent(source.value)}` : "";
    if ($("user-avatar").dataset.of !== picture) {
        $("user-avatar").dataset.of = picture;
        $("user-avatar").hidden = true; // The GitHub icon stays until the picture is there.
        if (picture) $("user-avatar").src = picture;
        else $("user-avatar").removeAttribute("src");
    }
    $("skipped").hidden = !state.skipped.length;
    $("skipped-title").textContent = `Left out: ${state.skipped.length} ${state.skipped.length === 1 ? "repository" : "repositories"}`;
    $("skipped-help").hidden = !state.folders.length;
    $("skipped-list").replaceChildren(...state.skipped.map((item) => make("li", "", `${item.path}: ${item.reason}`)));
}

function openAccount(text) {
    return send("/api/source", { text }, { tone: "loading", text: "Looking for your forks..." });
}

function renderKnownAccounts() {
    const names = state.remembered || [];
    const list = $("known-accounts");
    list.hidden = !names.length;
    if (list.dataset.names !== names.join(" ")) { // Rebuild only after a change; the pictures stay.
        list.dataset.names = names.join(" ");
        list.replaceChildren(...names.map((name) => {
            const open = make("button", "ghost-button known-account");
            open.type = "button";
            const picture = make("span", "known-picture", name[0].toUpperCase());
            const image = make("img");
            image.alt = "";
            image.hidden = true; // The first letter stays until the picture is there.
            image.addEventListener("load", () => { image.hidden = false; });
            image.src = `/avatar?of=${encodeURIComponent(name)}`;
            picture.append(image);
            picture.setAttribute("aria-hidden", "true");
            open.append(picture, make("span", "known-name", name));
            open.addEventListener("click", () => openAccount(name));
            const forget = make("button", "known-forget", "×");
            forget.type = "button";
            forget.title = "Remove from this list. Nothing changes on GitHub.";
            forget.setAttribute("aria-label", `Remove ${name} from this list`);
            forget.addEventListener("click", () => send("/api/forget", { name }));
            const item = make("li");
            item.append(open, forget);
            return item;
        }));
    }
    for (const button of list.querySelectorAll("button")) button.disabled = syncing();
}

function visible(repo) {
    const search = $("repo-search").value.trim().toLowerCase();
    return (filter === "all" || repo.status === filter)
        && (!search || `${repo.name} ${repo.upstream}`.toLowerCase().includes(search));
}

function renderRows() {
    const focused = document.activeElement && document.activeElement.id;
    const place = (repo) => ORDER.indexOf(repo.status);
    const rows = state.repos.filter(visible).sort((a, b) => place(a) - place(b)).map((repo) => {
        const row = make("li", `repo-row ${ROW_CLASSES[repo.status]}${repo.old ? " is-old" : ""}`);
        const cell = make("span", "repo-select");
        const box = make("input");
        box.type = "checkbox";
        box.id = `choose-${repo.id}`;
        box.disabled = repo.old || locked();
        box.checked = selected.has(repo.id);
        box.setAttribute("aria-label", `Choose ${repo.name}`);
        box.addEventListener("change", () => {
            if (box.checked) selected.add(repo.id);
            else selected.delete(repo.id);
            render();
        });
        // Only a fork that can be synchronized has a checkbox.
        if (repo.status === "ready") cell.append(box);

        // A click on the name chooses a fork that can be synchronized; other names lead to GitHub.
        const name = make(repo.status === "ready" ? "label" : "div", "repo-name");
        if (repo.status === "ready") {
            name.textContent = repo.name;
            name.htmlFor = box.id;
            name.classList.toggle("is-disabled", box.disabled);
            if (box.disabled) box.title = syncing() ? "Available after the sync." : "Available after the check.";
        } else name.append(link(repo.web_url, repo.name, "repo-link"));
        name.title = repo.path;
        const status = make("span", "repo-status", LABELS[repo.status]);
        const info = make("div", "repo-meta", repo.message);
        if (repo.compare_url) info.append(link(repo.compare_url, "Compare on GitHub", "repo-compare"));
        const upstream = make("div", "repo-meta repo-upstream");
        upstream.append(link(repo.upstream_web_url, repo.upstream));
        row.append(cell, name, status, info, upstream, make("div", "repo-meta repo-last-sync", when(repo.last_sync)));
        return row;
    });
    if (!rows.length) {
        const text = state.repos.length ? "No fork matches the search." : state.job ? "Looking for forks..." : waiting() ? `Your forks appear here by themselves at ${state.continues_at}.` : "No forks yet.";
        rows.push(make("li", "repo-meta", text));
    }
    $("repo-list").replaceChildren(...rows);
    if (focused && focused.startsWith("choose-") && $(focused)) $(focused).focus();
}

function renderButtons() {
    const number = chosen().length;
    $("sync-button").disabled = locked() || !number;
    $("sync-button").querySelector(".sync-title").textContent = number ? `SYNC CHOSEN (${number})` : "SYNC CHOSEN";
    $("sync-button").setAttribute("aria-label", `SYNC CHOSEN, ${forks(number)}`);
    $("sync-all-button").disabled = locked() || !ready().length;
    const eligible = state.repos.filter((repo) => repo.status === "ready").length;
    $("sync-eligible-count").textContent = eligible ? `${forks(eligible)} READY TO SYNC` : "No READY TO SYNC forks";
    $("refresh-button").disabled = locked();
    for (const id of ["signout-button", "first-step-button"]) $(id).disabled = syncing();
}

function renderHistory() {
    const lines = state.history.map((entry) => make("li", "", `${entry.name}: ${entry.result} - ${entry.message} (${when(entry.time)})`));
    $("sync-history").replaceChildren(...(lines.length ? lines : [make("li", "", "No sync yet.")]));
}

// Confirmation

let toSync = [];
let focusBefore = null;

function ask(repos) {
    if (!repos.length || locked()) return;
    toSync = repos.map((repo) => repo.id);
    const names = repos.map((repo) => `• ${repo.name} (${repo.branch}, ${repo.behind} new)`);
    $("sync-confirm-message").textContent =
        `The new commits of the original will be sent to ${forks(repos.length)}:\n${names.join("\n")}\n\nYour local files stay as they are.`;
    focusBefore = document.activeElement;
    document.querySelector("main").inert = true;
    $("sync-confirm-modal").hidden = false;
    $("sync-confirm-cancel").focus();
}

function closeQuestion() {
    $("sync-confirm-modal").hidden = true;
    document.querySelector("main").inert = false;
    if (focusBefore) focusBefore.focus();
}

$("sync-button").addEventListener("click", () => ask(chosen()));
$("sync-all-button").addEventListener("click", () => ask(ready()));
$("sync-confirm-cancel").addEventListener("click", closeQuestion);
$("sync-confirm-backdrop").addEventListener("click", closeQuestion);
$("sync-confirm-confirm").addEventListener("click", async () => {
    closeQuestion();
    selected = new Set(toSync);
    if (await send("/api/sync", { ids: toSync, confirm: true }, { tone: "loading", text: "Preparing to sync..." }) && !state.job) {
        selected.clear();
        render();
    }
});
$("sync-confirm-modal").addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeQuestion();
    if (event.key === "Tab") {
        event.preventDefault();
        const other = document.activeElement === $("sync-confirm-cancel") ? "confirm" : "cancel";
        $(`sync-confirm-${other}`).focus();
    }
});

// Account, search and refresh

$("refresh-button").addEventListener("click", () => send("/api/refresh"));
$("user-avatar").addEventListener("load", () => { $("user-avatar").hidden = false; });
$("user-avatar").addEventListener("error", () => { $("user-avatar").hidden = true; });
$("signout-button").addEventListener("click", async () => {
    if (await send("/api/sign-out")) $("first-step-text").focus();
});
$("first-step-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = $("first-step-text").value.trim();
    if (syncing() || !text) return;
    if (await openAccount(text)) $("first-step-text").value = "";
});
$("repo-search").addEventListener("input", render);

// Status filter

const trigger = $("status-filter-trigger");
const menu = $("status-filter-menu");
const options = [...menu.querySelectorAll("[role=option]")];

function openMenu(open) {
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    if (open) options.find((option) => option.dataset.value === filter).focus();
}

function pick(option) {
    filter = option.dataset.value;
    $("status-filter").dataset.value = filter;
    $("status-filter-value").textContent = option.textContent;
    for (const each of options) {
        each.classList.toggle("is-selected", each === option);
        each.setAttribute("aria-selected", String(each === option));
        each.tabIndex = each === option ? 0 : -1;
    }
    openMenu(false);
    trigger.focus();
    render();
}

trigger.addEventListener("click", () => openMenu(menu.hidden));
document.addEventListener("click", (event) => {
    if (!$("status-filter").contains(event.target)) openMenu(false);
});
for (const option of options) option.addEventListener("click", () => pick(option));
menu.addEventListener("keydown", (event) => {
    const index = options.indexOf(document.activeElement);
    if (event.key === "ArrowDown") options[(index + 1) % options.length].focus();
    else if (event.key === "ArrowUp") options[(index - 1 + options.length) % options.length].focus();
    else if (event.key === "Enter" || event.key === " ") pick(options[index]);
    else if (event.key === "Escape") { openMenu(false); trigger.focus(); }
    else return;
    event.preventDefault();
});

load();
