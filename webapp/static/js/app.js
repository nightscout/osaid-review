// A form marked data-autosubmit submits as soon as a select or checkbox in it changes (the local
// user switcher, the pull request filters, the tab the home page opens on). Without JavaScript,
// the form's own button does it. Delegated, so it keeps working after the tab bar is swapped.
document.addEventListener("change", (event) => {
  const control = event.target;
  if (!(control instanceof HTMLSelectElement || control instanceof HTMLInputElement)) return;
  if (control instanceof HTMLInputElement && control.type !== "checkbox") return;
  const form = control.closest("form[data-autosubmit]");
  if (form) form.requestSubmit();
});

// The Filter menu of a pull request list (details[data-filter-menu]). Ticking a box submits the
// form (above) and the page comes back with the menu closed, so the menu is reopened once after a
// box in it was changed: several can be ticked one after the other. Closing it is below, with the
// other menus. Without JavaScript it is a plain details element.
const filterMenu = document.querySelector("details[data-filter-menu]");
if (filterMenu) {
  const key = "filter-menu-open";
  try {
    if (sessionStorage.getItem(key) === location.pathname) filterMenu.open = true;
    sessionStorage.removeItem(key);
  } catch (e) { /* stays closed */ }
  filterMenu.addEventListener("change", () => {
    try { sessionStorage.setItem(key, location.pathname); } catch (e) { /* stays closed */ }
  }, true);
}

// The menus over a pull request list (details[name="list-menu"]: Filter, +, the caret, Projects).
// One is open at a time (the shared name does that in current browsers, the toggle listener in the
// rest), a press outside or Escape closes it, and a panel that would leave the window on the left
// is moved back in. Delegated, so it keeps working after the tab bar is swapped.
(() => {
  const openMenus = () => document.querySelectorAll('details[name="list-menu"][open]');
  document.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!(menu instanceof HTMLDetailsElement) || menu.getAttribute("name") !== "list-menu" || !menu.open) return;
    openMenus().forEach((other) => { if (other !== menu) other.open = false; });
    const panel = menu.querySelector("summary + *");
    panel.style.translate = "";
    const over = 8 - panel.getBoundingClientRect().left;
    if (over > 0) panel.style.translate = `${over}px 0`;
  }, true);
  document.addEventListener("click", (event) => {
    // composedPath: what was pressed may be gone from the panel by now (a removed chip)
    const path = event.composedPath();
    openMenus().forEach((menu) => { if (!path.includes(menu)) menu.open = false; });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    openMenus().forEach((menu) => {
      menu.open = false;
      menu.querySelector("summary").focus();
    });
  });
})();

// A strategy's form offers its runners (GitHub Actions, this computer, a command to copy): the
// selected one's details, help and limits are shown (data-for-runner), and the one button takes
// its words and is disabled while its limits are reached. Without JavaScript the server goes by
// the radio sent.
document.querySelectorAll("form.strategy-form").forEach((form) => {
  const radios = Array.from(form.querySelectorAll("input[name=runner][type=radio]"));
  if (radios.length === 0) return;
  const button = form.querySelector("[data-runner-button]");
  const update = () => {
    const chosen = radios.find((radio) => radio.checked);
    if (!chosen) return;
    form.querySelectorAll("[data-for-runner]").forEach((element) => {
      element.hidden = element.dataset.forRunner !== chosen.value;
    });
    if (button) {
      const labels = JSON.parse(button.dataset.labels || "{}");
      const blocked = (button.dataset.blocked || "").split(" ").filter(Boolean);
      if (labels[chosen.value]) button.textContent = labels[chosen.value];
      button.disabled = blocked.includes(chosen.value);
    }
  };
  radios.forEach((radio) => radio.addEventListener("change", update));
  update();
});

// A field with data-show-if (a JSON object: field name -> the values that show it) is shown
// only while every field it names has one of those values. A hidden field's controls are
// disabled, so nothing is sent for it; the server drops it as well. Fields can depend on
// fields that are themselves hidden, so the pass repeats until nothing changes.
document.querySelectorAll("form.strategy-form").forEach((form) => {
  const dependent = Array.from(form.querySelectorAll("[data-show-if]"));
  if (dependent.length === 0) return;

  const valueOf = (name) => {
    const controls = Array.from(form.elements).filter((c) => c.name === `f_${name}` && !c.disabled);
    if (controls.length === 0) return null; // the field is not on the page, or is hidden
    const first = controls[0];
    if (first.type === "radio") {
      const checked = controls.find((c) => c.checked);
      return checked ? checked.value : null;
    }
    if (first.type === "checkbox") return first.checked ? "true" : "false";
    return first.value === "" ? null : first.value;
  };

  const update = () => {
    for (let pass = 0; pass <= dependent.length; pass += 1) {
      let changed = false;
      dependent.forEach((row) => {
        const wanted = JSON.parse(row.dataset.showIf);
        const shown = Object.entries(wanted).every(([name, values]) => {
          const value = valueOf(name);
          return value !== null && values.map(String).includes(value);
        });
        if (row.hidden === shown) {
          row.hidden = !shown;
          row.querySelectorAll("input, select, textarea").forEach((c) => {
            c.disabled = !shown;
          });
          changed = true;
        }
      });
      if (!changed) break;
    }
  };

  form.addEventListener("change", update);
  update();
});

// A form with data-confirm asks first (cancelling a run). Delegated, so it keeps working after
// the run page swaps its content.
document.addEventListener("submit", (event) => {
  const message = event.target instanceof HTMLFormElement && event.target.dataset.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
});

// A button with data-copy="#id" puts that element's text on the clipboard. A <template> holds
// the text exactly as it is to be pasted when the page shows it otherwise (data-copy-shown names
// what is shown). Where the browser refuses (no permission, an address that is not secure), the
// shown text is opened and selected instead and the note says to copy it by hand.
document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-copy]") : null;
  if (!button) return;
  const source = document.querySelector(button.dataset.copy);
  if (!source) return;
  const text =
    source instanceof HTMLTemplateElement ? source.content.textContent : source.textContent;
  const shown =
    (button.dataset.copyShown && document.querySelector(button.dataset.copyShown)) || source;
  const note = button.parentElement && button.parentElement.querySelector("[data-copied]");
  const say = (message, seconds) => {
    if (!note) return;
    note.textContent = message;
    note.hidden = false;
    window.setTimeout(() => {
      note.hidden = true;
    }, seconds * 1000);
  };
  const byHand = () => {
    const fold = shown.closest("details");
    if (fold) fold.open = true;
    selectText(shown);
    say("Selected. Press Ctrl+C (Cmd+C on a Mac) to copy.", 6);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => say("Copied", 2), byHand);
  } else {
    byHand();
  }
});

function selectText(element) {
  const range = document.createRange();
  range.selectNodeContents(element);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}

// A box marked data-clamp (with an id) shows about ten lines, faded at the bottom edge, with a
// "Show all" button under it ("Show less" once opened). The page is served with the whole text, so
// without JavaScript nothing is cut. The button is added only when the text is taller than the
// clamp, so short text looks as it always did. Collapsing keeps the button where it was on the
// screen, so the page does not jump away from the box. Called again when the run page swaps in
// its content.
function clampBoxes() {
  document.querySelectorAll("[data-clamp]:not([data-clamp-ready])").forEach((box) => {
    if (!box.id) return;
    box.dataset.clampReady = "";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "linkbtn clamp-toggle";
    button.setAttribute("aria-controls", box.id);
    button.hidden = true;
    box.after(button);
    let open = false;
    const draw = () => {
      box.classList.toggle("is-clamped", !open);
      button.setAttribute("aria-expanded", String(open));
      button.textContent = open ? "Show less" : "Show all";
    };
    // Whether the text is taller than the clamp (it wraps differently as the window changes)
    const taller = () => {
      const clamped = box.classList.contains("is-clamped");
      box.classList.add("is-clamped");
      const over = box.scrollHeight > box.clientHeight + 1;
      box.classList.toggle("is-clamped", clamped);
      return over;
    };
    const place = () => {
      if (!box.isConnected) return window.removeEventListener("resize", place);
      button.hidden = !(open || taller());
      box.classList.toggle("is-clamped", !open && !button.hidden);
    };
    button.addEventListener("click", () => {
      const before = button.getBoundingClientRect().top;
      open = !open;
      draw();
      if (!open) window.scrollBy(0, button.getBoundingClientRect().top - before);
    });
    draw();
    place();
    window.addEventListener("resize", place);
  });
}
clampBoxes();

// While a run is active its page asks <status.json> every 5 seconds and rewrites the progress
// region from the answer (as text, never markup). When the state changes or the run is over, it
// fetches the page itself and swaps the main content in, so the result appears without a reload.
// Each check can cost the server GitHub API calls, so nothing is asked while the page is hidden
// (another tab, a minimised window). When it is shown again it checks at once if the last check
// was more than 5 seconds ago, then carries on every 5 seconds. One check at a time: a slow one is
// not joined by the next.
(function followRun() {
  const INTERVAL = 5000;
  let timer = null;
  let asking = false;
  let lastPoll = Date.now(); // the page as served, or as last swapped in, is as fresh as a poll

  const hidden = () => document.visibilityState === "hidden";

  const region = () => document.querySelector("[data-run-poll]");

  // "Checked N seconds ago" keeps counting between the checks. `checkedAt` is when the server
  // last asked the strategy, by this browser's clock.
  let checkedAt = null;
  const setChecked = (seconds) => {
    checkedAt = typeof seconds === "number" ? Date.now() - seconds * 1000 : null;
  };
  const checkedText = () => {
    if (checkedAt === null) return "Not checked yet.";
    const seconds = Math.max(0, Math.round((Date.now() - checkedAt) / 1000));
    if (seconds >= 120) return `Checked ${Math.floor(seconds / 60)} minutes ago.`;
    return `Checked ${seconds} ${seconds === 1 ? "second" : "seconds"} ago.`;
  };
  const tick = () => {
    const element = document.querySelector("[data-checked]");
    if (element && region()) element.textContent = checkedText();
  };
  const readChecked = () => {
    const element = document.querySelector("[data-checked]");
    const seconds = element ? element.dataset.seconds : "";
    setChecked(seconds === undefined || seconds === "" ? null : Number(seconds));
  };

  const swapPage = async () => {
    const response = await fetch(window.location.href, {
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    });
    if (!response.ok) return;
    const next = new DOMParser().parseFromString(await response.text(), "text/html");
    const fresh = next.querySelector("main.page");
    const current = document.querySelector("main.page");
    if (fresh && current) current.replaceChildren(...Array.from(fresh.childNodes));
    const title = next.querySelector("title");
    if (title) document.title = title.textContent;
    clampBoxes();
    start();
  };

  const drawSteps = (list, steps) => {
    list.replaceChildren(
      ...steps.map((step) => {
        const item = document.createElement("li");
        item.className = `step step-${step.state}${step.conclusion ? ` step-${step.conclusion}` : ""}`;
        const mark = document.createElement("span");
        mark.className = "step-mark";
        mark.setAttribute("aria-hidden", "true");
        mark.textContent = step.mark;
        const name = document.createElement("span");
        name.className = "step-name";
        name.textContent = step.name;
        const time = document.createElement("span");
        time.className = "muted";
        time.textContent = step.time;
        item.append(mark, name, time);
        return item;
      }),
    );
    list.hidden = steps.length === 0;
  };

  const show = (root, name, text) => {
    const element = root.querySelector(`[data-${name}]`);
    if (!element) return;
    element.textContent = text;
    element.hidden = !text;
  };

  const update = (root, data) => {
    const list = root.querySelector("[data-steps]");
    if (list) drawSteps(list, data.steps);
    const line = root.querySelector("[data-line]");
    if (line) {
      line.textContent = data.line;
      line.hidden = data.steps.length > 0 || !data.line;
    }
    show(root, "note", data.no_steps_note);
    show(root, "failed", data.could_not_check ? data.could_not_check_text : "");
    setChecked(data.checked_seconds_ago);
    tick();
    const overdue = root.querySelector("[data-overdue]");
    if (overdue) overdue.hidden = !data.overdue;
  };

  const poll = async () => {
    const root = region();
    if (!root) return stop();
    if (asking) return;
    asking = true;
    lastPoll = Date.now();
    try {
      const response = await fetch(root.dataset.runPoll, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        signal: AbortSignal.timeout(30000),
      });
      if (!response.ok) return;
      const data = await response.json();
      if (data.done || data.state !== root.dataset.runState) {
        stop();
        await swapPage();
        return;
      }
      update(root, data);
    } catch (error) {
      // offline or the server restarted: keep what is shown and try again at the next tick
    } finally {
      asking = false;
    }
  };

  const stop = () => {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
  };

  const start = () => {
    stop();
    readChecked();
    lastPoll = Date.now();
    if (region() && !hidden()) timer = window.setInterval(poll, INTERVAL);
  };

  document.addEventListener("visibilitychange", () => {
    if (hidden()) return stop();
    if (!region()) return;
    const overdue = Date.now() - lastPoll > INTERVAL;
    stop();
    timer = window.setInterval(poll, INTERVAL);
    tick();
    if (overdue) poll();
  });

  start();
  window.setInterval(tick, 1000);
})();

// While an agentic review or an autofill runs, its page ([data-follow]) is fetched every 5 seconds
// and only the parts marked data-live that changed are replaced, so the scroll position and opened
// sections stay. When it is over, a review's column is swapped in; an autofill's page loads again,
// because its form needs the scripts above. Asked less often while the page is hidden.
(function followSession() {
  const root = document.querySelector("[data-follow]");
  if (!root) return;
  const INTERVAL = 5000;
  const HIDDEN_INTERVAL = 30000;
  let timer = null; // null while asking, and once it is over

  const swap = (part, fresh) => {
    if (fresh && fresh.outerHTML !== part.outerHTML) part.replaceWith(document.adoptNode(fresh));
  };

  // Whether to go on asking
  const show = (page) => {
    const running = page.querySelector("[data-follow]");
    const next = running || (root.id && page.getElementById(root.id));
    // new commits change the whole page
    if (!next || next.dataset.head !== root.dataset.head) {
      window.location.reload();
      return false;
    }
    if (!running) swap(root, next);
    document.querySelectorAll("[data-live]").forEach((part) => {
      swap(part, page.querySelector(`[data-live="${part.dataset.live}"]`));
    });
    return Boolean(running);
  };

  const ask = async () => {
    timer = null;
    let more = true;
    try {
      const response = await fetch(window.location.href, {
        credentials: "same-origin",
        cache: "no-store",
        headers: { "X-Requested-With": "fetch" },
        signal: AbortSignal.timeout(30000),
      });
      if (response.redirected || (response.status >= 400 && response.status < 500)) {
        // signed out, or no longer allowed: let the browser show that
        window.location.reload();
        return;
      }
      if (response.ok) {
        more = show(new DOMParser().parseFromString(await response.text(), "text/html"));
      }
    } catch (error) {
      // offline or the server restarted: keep what is shown and ask again
    }
    if (more) wait();
  };

  const wait = () => {
    const hidden = document.visibilityState === "hidden";
    timer = window.setTimeout(ask, hidden ? HIDDEN_INTERVAL : INTERVAL);
  };

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" || timer === null) return;
    window.clearTimeout(timer);
    ask();
  });

  wait();
})();

// A pull request's page is drawn from what was last read from GitHub, and its heading says when
// ("Synced 12m ago", counted on here). When some of it was old, the heading says "Syncing…" instead
// while the server reads it again (pulls.pagerefresh). This asks the server every two seconds, for
// at most a minute, whether that check is done. When it found something new the page loads again,
// unless the person is typing in a form or it loaded again moments ago: then the heading offers a
// link that does. Otherwise the heading says when it was synced.
(function followPageSync() {
  const box = document.querySelector("[data-pr-sync]");
  if (!box) return;
  const text = box.querySelector("[data-sync-text]");
  const check = box.querySelector("[data-sync-check]");
  let syncedAt = Date.now() - Number(box.dataset.syncedSeconds || 0) * 1000;

  const ago = () => {
    const seconds = Math.max(0, Math.round((Date.now() - syncedAt) / 1000));
    if (seconds < 60) return "just now";
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return `${Math.floor(seconds / 86400)}d ago`;
  };
  const draw = () => {
    if (text) text.textContent = `Synced ${ago()}`;
  };
  window.setInterval(draw, 30000);
  if (!check) return;

  const INTERVAL = 2000;
  const LIMIT = 60000;
  const began = Date.now();
  const key = `pr-sync-reloaded:${window.location.pathname}`;

  const showAge = () => {
    draw();
    if (text) text.hidden = false;
  };
  const finish = (message, kind) => {
    showAge();
    check.replaceChildren(message);
    check.classList.add(kind);
  };
  const typing = () => {
    const active = document.activeElement;
    return Boolean(active && active.closest("form") && active.matches("input, textarea, select"));
  };
  const reloadedJustNow = () => {
    try {
      return Date.now() - Number(sessionStorage.getItem(key) || 0) < 30000;
    } catch (error) {
      return false;
    }
  };
  const showNew = () => {
    if (!typing() && !reloadedJustNow()) {
      try {
        sessionStorage.setItem(key, String(Date.now()));
      } catch (error) {
        // not kept: the page still loads again once
      }
      window.location.reload();
      return;
    }
    const link = document.createElement("a");
    link.href = window.location.href;
    link.textContent = "GitHub has changes: show them";
    finish(link, "is-done");
  };
  const poll = async () => {
    try {
      const response = await fetch(box.dataset.prSync, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (response.ok) {
        const data = await response.json();
        if (data.changed) return showNew();
        if (!data.checking) {
          if (data.failed) return finish("GitHub could not be reached just now", "is-failed");
          if (typeof data.synced_seconds_ago === "number") {
            syncedAt = Date.now() - data.synced_seconds_ago * 1000;
          }
          showAge();
          return check.remove();
        }
      }
    } catch (error) {
      // offline or the server restarted: ask again at the next tick
    }
    if (Date.now() - began > LIMIT) {
      return finish("Still checking GitHub: reload the page later for the latest", "is-failed");
    }
    window.setTimeout(poll, INTERVAL);
  };
  window.setTimeout(poll, 1000);
})();

// Parts of a pull request's page that wait on GitHub (a failing check's steps, errors and log, in
// the side rail and on the Checks tab) are drawn without them when GitHub was not asked lately, and
// marked data-load-after with the address of the same part with them read (pulls.rail,
// checks_view). This asks that address once the page is shown and puts the answer in the part's
// place. When it cannot (GitHub or the server failed), the part keeps what it has and says so.
(function loadAfter() {
  const parts = document.querySelectorAll("[data-load-after]");
  const failed = (part) => {
    for (const line of part.querySelectorAll("[data-loading-text]")) {
      line.textContent = "Could not load this from GitHub just now. Reload the page to try again.";
    }
  };
  for (const part of parts) {
    const address = part.dataset.loadAfter;
    if (!address) continue;
    fetch(address, { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(async (response) => {
        if (!response.ok) return failed(part);
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const fresh = page.body.firstElementChild;
        if (!fresh || fresh.tagName !== part.tagName) return failed(part);
        part.replaceWith(document.adoptNode(fresh));
        clampBoxes();
      })
      .catch(() => failed(part));
  }
})();

// "Change" on a pull request's Assignees card opens the form in the card. Without JavaScript, or
// when the form cannot be fetched, the link opens it on a page of its own.
document.addEventListener("click", async (event) => {
  const link = event.target instanceof Element && event.target.closest("a[data-assignees-edit]");
  if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (link.dataset.busy) return;
  link.dataset.busy = "1";
  try {
    const response = await fetch(link.dataset.assigneesEdit, { credentials: "same-origin" });
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const form = page.querySelector("[data-assignees-now]");
    if (!response.ok || !form) throw new Error("no form");
    const card = link.closest("[data-assignees]");
    card.querySelector("[data-assignees-now]").replaceWith(document.adoptNode(form));
    link.remove();
    multiCombos(card);
    card.querySelector(".mcombo-input")?.focus();
  } catch (error) {
    window.location.assign(link.href);
  }
});

// A pull request's page pins the nav band and its own heading while scrolling. The rail and
// in-page links sit below both, so their heights are kept in --head-h and --pin-h; the heading
// gets a shadow once it is pinned.
const pin = document.querySelector("[data-pin]");
if (pin) {
  const head = document.querySelector(".app-head");
  const root = document.documentElement;
  let headHeight = 0;
  const stuck = () => pin.classList.toggle("stuck", pin.getBoundingClientRect().top <= headHeight + 0.5);
  const measure = () => {
    headHeight = head && getComputedStyle(head).position === "sticky" ? head.offsetHeight : 0;
    root.style.setProperty("--head-h", `${headHeight}px`);
    root.style.setProperty("--pin-h", `${pin.offsetHeight}px`);
    stuck();
  };
  new ResizeObserver(measure).observe(pin);
  if (head) new ResizeObserver(measure).observe(head);
  window.addEventListener("scroll", stuck, { passive: true });
  measure();
}

// The conversation reads oldest first or newest first; the choice is remembered in this browser.
// Entries are moved, not restyled, so the reading order and the visual order stay the same.
document.querySelectorAll("[data-order-for]").forEach((control) => {
  const list = document.getElementById(control.dataset.orderFor);
  if (!list) return;
  const more = list.querySelector(".tl-more");
  const entries = Array.from(list.children).filter((item) => item !== more);
  const key = "conversation-order";
  const apply = (order) => {
    const newest = order === "newest";
    const ordered = newest ? [...entries].reverse() : [...entries];
    if (more) (newest ? ordered.push(more) : ordered.unshift(more));
    list.replaceChildren(...ordered);
    control.querySelectorAll("button[data-order]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.order === order));
    });
  };
  control.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-order]");
    if (!button) return;
    apply(button.dataset.order);
    try { localStorage.setItem(key, button.dataset.order); } catch (e) { /* not kept */ }
  });
  let saved = "oldest";
  try { saved = localStorage.getItem(key) || "oldest"; } catch (e) { /* default */ }
  apply(saved);
  control.hidden = false;
});

// The Files changed tab marks the file being read in its file list.
document.querySelectorAll("[data-spy]").forEach((layout) => {
  const links = Array.from(layout.querySelectorAll("a[data-spy-link]"));
  const sections = links.map((a) => document.getElementById(a.hash.slice(1))).filter(Boolean);
  const mark = () => {
    const offset = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--head-h") || 0)
      + parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--pin-h") || 0) + 24;
    let current = sections[0];
    sections.forEach((section) => { if (!section.hidden && section.getBoundingClientRect().top <= offset) current = section; });
    links.forEach((a) => a.setAttribute("aria-current", String(current !== undefined && a.hash === `#${current.id}`)));
  };
  window.addEventListener("scroll", mark, { passive: true });
  mark();
});

// The file tree's filter: by name, and optionally only files with CI errors or with comments.
// The diffs of files it hides are hidden too.
document.querySelectorAll("[data-file-filter]").forEach((side) => {
  const input = side.querySelector("input[type=search]");
  const only = Array.from(side.querySelectorAll("input[data-only]"));
  const none = side.querySelector(".ft-none");
  const apply = () => {
    const query = input.value.trim().toLowerCase();
    const needs = only.filter((box) => box.checked).map((box) => box.dataset.only);
    let shown = 0;
    side.querySelectorAll("li.ft-file").forEach((item) => {
      const match = (!query || item.dataset.path.toLowerCase().includes(query))
        && needs.every((need) => Number(item.dataset[need]) > 0);
      item.hidden = !match;
      shown += match ? 1 : 0;
      const section = document.getElementById(item.querySelector("a").hash.slice(1));
      if (section) section.hidden = !match;
    });
    Array.from(side.querySelectorAll("li.ft-dir")).reverse().forEach((dir) => {
      dir.hidden = dir.querySelector("li.ft-file:not([hidden])") === null;
      if (query || needs.length) dir.querySelector("details").open = true;
    });
    if (none) none.hidden = shown > 0;
    window.dispatchEvent(new Event("scroll"));
  };
  input.addEventListener("input", apply);
  only.forEach((box) => box.addEventListener("change", apply));
});

// The Files changed commit picker: a click shows one commit, a shift-click selects the range from
// the current selection to that commit. A range covering every commit is "All commits".
document.querySelectorAll("[data-commit-pick]").forEach((menu) => {
  const shas = Array.from(menu.querySelectorAll("a[data-sha]")).map((a) => a.dataset.sha);
  const current = menu.dataset.current || "all";
  const anchor = current === "all" ? shas[0] : current.split("..")[0];
  menu.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-sha]");
    if (!link || !event.shiftKey) return;
    event.preventDefault();
    const [lo, hi] = [shas.indexOf(anchor), shas.indexOf(link.dataset.sha)].sort((a, b) => a - b);
    const params = new URLSearchParams(window.location.search);
    if (lo === 0 && hi === shas.length - 1) params.delete("commits");
    else params.set("commits", lo === hi ? shas[lo] : `${shas[lo]}..${shas[hi]}`);
    window.location.search = params.toString();
  });
});

// The pull request lists' filter box narrows the list as the person types: a moment after the last
// key (Enter: at once) the filtered page is fetched and only its parts marked data-list-part are
// swapped in, so the box keeps its focus and cursor. The address is replaced, not added to, so Back
// leaves the list instead of undoing the typing. An answer that is not a list (signed out, an
// error) sends the form instead, as Enter does without JavaScript.
const listSearch = document.querySelector("input[data-list-search]");
if (listSearch && listSearch.form) {
  const form = listSearch.form;
  const here = () => window.location.pathname + window.location.search;
  let sent = listSearch.value;
  let shown = here();
  let timer = null;
  let asking = null;
  const stop = () => {
    window.clearTimeout(timer);
    if (asking) asking.abort();
  };

  const swap = (page, url) => {
    document.querySelectorAll("[data-list-part]").forEach((part) => {
      const fresh = page.querySelector(`[data-list-part="${part.dataset.listPart}"]`);
      if (fresh) part.replaceWith(document.adoptNode(fresh));
    });
    document.querySelector("main").className = page.querySelector("main").className;
    if (url !== here()) window.history.replaceState(window.history.state, "", url);
    shown = url;
    // The forms that come back to this page (the tab bar's) come back to it as filtered now
    document.querySelectorAll("input[name=next]").forEach((input) => { input.value = url; });
    const bar = document.querySelector("[data-tabbar]");
    if (bar) bar.dataset.next = url;
    const count = document.querySelector("[data-count]").dataset.count;
    document.querySelector("[data-list-status]").textContent =
      `${count} pull request${count === "1" ? "" : "s"}`;
    groupedList();
  };

  const load = async (url) => {
    stop();
    asking = new AbortController(); // an older answer never lands on a newer one
    const { signal } = asking;
    const results = document.querySelector("[data-list-part=results]");
    results.setAttribute("aria-busy", "true");
    let response;
    let text;
    try {
      response = await fetch(url, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
        signal,
      });
      text = await response.text();
    } catch (error) {
      if (signal.aborted) return;
      // offline, or on the way to another page: keep the list, and let Enter ask again
      sent = null;
      results.removeAttribute("aria-busy");
      results.querySelector("[data-list-failed]").hidden = false;
      return;
    }
    const page = new DOMParser().parseFromString(text, "text/html");
    if (response.ok && page.querySelector("[data-list-part=results]")) swap(page, url);
    else form.requestSubmit();
  };

  const send = () => {
    window.clearTimeout(timer);
    if (listSearch.value === sent) return;
    sent = listSearch.value;
    load(`${window.location.pathname}?${new URLSearchParams(new FormData(form))}`);
  };
  listSearch.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(send, 350);
  });
  listSearch.addEventListener("search", send); // the browser's own clear button
  listSearch.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    send();
  });
  form.addEventListener("submit", stop); // a filter menu loads the page, with these words in it
  // Back to an entry a group's link added before the typing: same document, other words
  window.addEventListener("popstate", () => {
    if (here() === shown) return;
    listSearch.value = new URLSearchParams(window.location.search).get("q") || "";
    sent = listSearch.value;
    load(here());
  });
}

// "/" focuses the search, unless the person is already typing somewhere: the pull request lists'
// filter box where the page has one, otherwise the nav band's search.
document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
  const target = event.target;
  if (target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
  const search = document.querySelector("input[data-list-search]") || document.getElementById("app-q");
  if (!search) return;
  event.preventDefault();
  search.focus();
  search.select();
});

// A grouped pull request list ([data-prgrouped]): each group is a details element under its
// heading, and the list of groups ([data-prindex]) sits beside it on a wide screen and is a Jump to
// menu over it on a narrower one. Here: Expand all and Collapse all, the group in view marked in
// the list, Jump to, the keys [ and ] (previous and next group) and x (fold or open the group in
// view), and the groups someone folded kept for the next visit (per list and kind of grouping, in
// this browser). Without JavaScript every group is open and the list of groups is plain links.
// Called again when the filter box swaps the list, which lets go of the old one's listeners.
let groupedListEnd = null;
function groupedList() {
  if (groupedListEnd) groupedListEnd.abort();
  const grouped = document.querySelector("[data-prgrouped]");
  if (!grouped) return;
  groupedListEnd = new AbortController();
  const { signal } = groupedListEnd;
  const root = document.documentElement;
  const head = document.querySelector(".app-head");
  const index = grouped.querySelector("[data-prindex]");
  const list = grouped.querySelector(".prindex-list");
  const jump = grouped.querySelector("select[data-prindex-jump]");
  const boxes = [...grouped.querySelectorAll("details[data-prgroup]")];
  const links = new Map([...grouped.querySelectorAll("a[data-prindex-link]")].map((a) => [decodeURIComponent(a.hash.slice(1)), a]));
  const wide = window.matchMedia("(min-width: 1300px)");
  const key = `pr-groups-folded:${location.pathname}:${grouped.dataset.prgrouped}`;
  grouped.querySelectorAll("[data-prindex-tool]").forEach((tool) => { tool.hidden = false; });

  const save = () => {
    try { localStorage.setItem(key, JSON.stringify(boxes.filter((box) => !box.open).map((box) => box.dataset.prgroup))); } catch { /* not kept */ }
  };
  let folded = null;
  try { const kept = localStorage.getItem(key); if (kept !== null) folded = new Set(JSON.parse(kept)); } catch { /* none kept */ }
  if (folded) boxes.forEach((box) => { box.open = !folded.has(box.dataset.prgroup); });
  else if (window.matchMedia("(max-width: 760px)").matches) boxes.forEach((box, i) => { box.open = i === 0; });
  const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
  if (target && boxes.includes(target)) target.open = true;

  // The nav band (pinned from 761px) and, on a narrower screen, the Jump to bar sit over the list
  let top = 0;
  const measure = () => {
    const headHeight = head && getComputedStyle(head).position === "sticky" ? head.offsetHeight : 0;
    const indexHeight = wide.matches ? 0 : index.offsetHeight;
    root.style.setProperty("--head-h", `${headHeight}px`);
    root.style.setProperty("--index-h", `${indexHeight}px`);
    top = headHeight + indexHeight;
  };

  // The group in view: the last whose heading has reached the top of the list. The last few groups'
  // headings may never get there, as the page ends first: there it is the group last moved to (by
  // its link, Jump to or a key) while its heading is in sight, and otherwise, at the end of the page,
  // the last group whose heading is in sight. Scrolling by hand lets go of the group moved to.
  let current = null;
  let pinned = null;
  const inSight = (box) => {
    const at = box.getBoundingClientRect().top;
    return at >= top - 16 && at < window.innerHeight;
  };
  const mark = () => {
    let found = boxes[0];
    for (const box of boxes) {
      if (box.getBoundingClientRect().top - top > 16) break;
      found = box;
    }
    if (pinned && inSight(pinned)) found = pinned;
    else if (window.scrollY + window.innerHeight >= root.scrollHeight - 2) {
      for (const box of boxes) if (inSight(box)) found = box;
    }
    if (found === current) return;
    current = found;
    links.forEach((link, id) => {
      if (id === found.id) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    });
    if (jump) jump.value = found.id;
    const link = links.get(found.id);
    if (link && wide.matches && list.scrollHeight > list.clientHeight) {
      const above = link.offsetTop - list.scrollTop;
      if (above < 0 || above + link.offsetHeight > list.clientHeight) list.scrollTop = link.offsetTop - list.clientHeight / 2;
    }
  };
  let queued = false;
  const later = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; mark(); });
  };

  const show = (box, focus) => {
    pinned = box;
    box.open = true;
    box.scrollIntoView({ block: "start" });
    if (focus) box.querySelector("summary").focus({ preventScroll: true });
    current = null;
    mark();
  };

  // A heading pressed (by pointer or keyboard) changes what is kept, once its details has toggled
  boxes.forEach((box) => {
    box.querySelector(":scope > summary").addEventListener("click", () => window.setTimeout(save));
  });
  grouped.querySelectorAll("[data-fold-all]").forEach((button) => {
    button.addEventListener("click", () => {
      const open = button.dataset.foldAll === "open";
      boxes.forEach((box) => { box.open = open; });
      save();
      later();
    });
  });
  links.forEach((link, id) => {
    link.addEventListener("click", () => {
      const box = document.getElementById(id);
      if (!box) return;
      box.open = true;
      pinned = box;
      current = null;
      later();
    });
  });
  if (jump) {
    jump.addEventListener("change", () => {
      const box = document.getElementById(jump.value);
      if (box) show(box, false);
    });
  }
  document.addEventListener("keydown", (event) => {
    if (!["[", "]", "x"].includes(event.key) || event.metaKey || event.ctrlKey || event.altKey) return;
    const at = event.target;
    if (at instanceof HTMLElement && (at.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName))) return;
    const here = (at instanceof HTMLElement && at.closest("details[data-prgroup]")) || current || boxes[0];
    const i = boxes.indexOf(here);
    event.preventDefault();
    if (event.key === "x") {
      here.open = !here.open;
      save();
      if (!here.open && here.getBoundingClientRect().top < top) show(here, true);
      return;
    }
    const next = boxes[event.key === "]" ? Math.min(i + 1, boxes.length - 1) : Math.max(i - 1, 0)];
    show(next, true);
  }, { signal });

  const sizes = new ResizeObserver(() => { measure(); later(); });
  sizes.observe(index);
  if (head) sizes.observe(head);
  signal.addEventListener("abort", () => sizes.disconnect());
  window.addEventListener("scroll", later, { passive: true, signal });
  const letGo = () => { if (pinned) { pinned = null; later(); } };
  window.addEventListener("wheel", letGo, { passive: true, signal });
  window.addEventListener("touchmove", letGo, { passive: true, signal });
  document.addEventListener("keydown", (event) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) letGo();
  }, { signal });
  window.addEventListener("resize", later, { signal });
  boxes.forEach((box) => { box.addEventListener("toggle", later); });
  measure();
  mark();
}
groupedList();

// The text, with each place a typed word matches wrapped in <mark> (built as nodes, never markup)
const comboMarked = (text, words) => {
  const lower = text.toLowerCase();
  const hits = new Array(text.length).fill(false);
  words.forEach((word) => {
    let at = lower.indexOf(word);
    while (word && at !== -1) {
      for (let i = at; i < at + word.length; i++) hits[i] = true;
      at = lower.indexOf(word, at + word.length);
    }
  });
  const parts = document.createDocumentFragment();
  let i = 0;
  while (i < text.length) {
    let j = i;
    while (j < text.length && hits[j] === hits[i]) j++;
    const piece = text.slice(i, j);
    if (hits[i]) {
      const mark = document.createElement("mark");
      mark.textContent = piece;
      parts.append(mark);
    } else {
      parts.append(piece);
    }
    i = j;
  }
  return parts;
};

// A <select data-combobox> becomes a box to type in: the options are listed under it, narrowed to
// those with every typed word in them (the matches marked; those matching in the part after the
// last "/" first), and chosen with the mouse or the arrow
// keys and Enter. Escape, or leaving the box, puts back the option that was chosen. Choosing one
// sets the select's value and fires its change event, so a data-autosubmit form submits as before.
// The select stays in the form (hidden) and is what is sent; without JavaScript it is the plain
// select. The box follows the ARIA combobox pattern (a listbox popup, aria-activedescendant).
let comboCount = 0;
document.querySelectorAll("select[data-combobox]").forEach((select) => {
  const id = `combo-${++comboCount}`;
  const options = Array.from(select.options).map((option, index) => ({
    value: option.value,
    text: option.textContent.trim(),
    id: `${id}-${index}`,
  }));
  const chosenText = () => {
    const chosen = select.options[select.selectedIndex];
    return chosen ? chosen.textContent.trim() : "";
  };

  const box = document.createElement("span");
  box.className = "combo";
  const input = document.createElement("input");
  input.type = "text";
  input.id = `${id}-input`;
  input.className = "combo-input";
  input.value = chosenText();
  input.autocomplete = "off";
  input.spellcheck = false;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("aria-controls", `${id}-list`);
  if (select.dataset.comboboxPlaceholder) input.placeholder = select.dataset.comboboxPlaceholder;
  const popup = document.createElement("div");
  popup.className = "combo-popup";
  popup.hidden = true;
  const list = document.createElement("ul");
  list.id = `${id}-list`;
  list.className = "combo-list";
  list.setAttribute("role", "listbox");
  const empty = document.createElement("p");
  empty.className = "combo-empty";
  empty.textContent = "Nothing matches.";
  empty.hidden = true;
  const status = document.createElement("span");
  status.className = "sr-only";
  status.setAttribute("aria-live", "polite");
  popup.append(list, empty);
  box.append(input, popup, status);
  select.hidden = true;
  select.tabIndex = -1;
  select.after(box);
  // the select's label (or the one it sits in) now names the box
  const label = select.closest("label") || (select.id && document.querySelector(`label[for="${select.id}"]`));
  if (label) {
    label.htmlFor = input.id;
    label.classList.add("has-combo");
  }

  let shown = [];
  let active = -1;


  // An "owner/name" option shows the owner quieter than the name
  const render = (option, words) => {
    const item = document.createElement("li");
    item.id = option.id;
    item.className = "combo-option";
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(option.value === select.value));
    const slash = option.text.lastIndexOf("/");
    if (slash > 0) {
      const owner = document.createElement("span");
      owner.className = "combo-owner";
      owner.append(comboMarked(option.text.slice(0, slash + 1), words));
      const name = document.createElement("span");
      name.className = "combo-name";
      name.append(comboMarked(option.text.slice(slash + 1), words));
      item.append(owner, name);
    } else {
      item.append(comboMarked(option.text, words));
    }
    return item;
  };

  const setActive = (index) => {
    const items = list.children;
    if (active >= 0 && items[active]) items[active].classList.remove("is-active");
    active = index;
    if (active >= 0 && items[active]) {
      items[active].classList.add("is-active");
      items[active].scrollIntoView({ block: "nearest" });
      input.setAttribute("aria-activedescendant", items[active].id);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  };

  const filter = (query) => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    // Every typed word somewhere in the option; those with them all in the part after the last
    // "/" (a repository's own name, not its owner's) first, each group in the select's order
    const name = (option) => option.text.slice(option.text.lastIndexOf("/") + 1).toLowerCase();
    const found = options.filter((option) => words.every((word) => option.text.toLowerCase().includes(word)));
    const inName = (option) => words.every((word) => name(option).includes(word));
    shown = words.length
      ? [...found.filter(inName), ...found.filter((option) => !inName(option))]
      : options.slice();
    list.replaceChildren(...shown.map((option) => render(option, words)));
    empty.hidden = shown.length > 0;
    status.textContent = words.length ? `${shown.length} ${shown.length === 1 ? "match" : "matches"}` : "";
    const current = shown.findIndex((option) => option.value === select.value);
    setActive(words.length ? (shown.length ? 0 : -1) : current);
  };

  const open = () => {
    if (!popup.hidden) return;
    filter("");
    popup.hidden = false;
    box.classList.add("is-open");
    input.setAttribute("aria-expanded", "true");
    input.select();
  };
  const close = (restore) => {
    popup.hidden = true;
    box.classList.remove("is-open");
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    status.textContent = "";
    if (restore) input.value = chosenText();
  };
  const choose = (option) => {
    const changed = option.value !== select.value;
    select.value = option.value;
    input.value = option.text;
    close(false);
    if (changed) select.dispatchEvent(new Event("change", { bubbles: true }));
  };

  input.addEventListener("focus", open);
  input.addEventListener("click", open);
  input.addEventListener("input", () => {
    if (popup.hidden) {
      popup.hidden = false;
      box.classList.add("is-open");
      input.setAttribute("aria-expanded", "true");
    }
    filter(input.value);
  });
  input.addEventListener("blur", () => close(true));
  input.addEventListener("keydown", (event) => {
    const count = shown.length;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        if (popup.hidden) return open();
        if (count) setActive(active < count - 1 ? active + 1 : 0);
        break;
      case "ArrowUp":
        event.preventDefault();
        if (popup.hidden) return open();
        if (count) setActive(active > 0 ? active - 1 : count - 1);
        break;
      case "Home":
      case "End":
        if (popup.hidden || !count || !event.ctrlKey) return;
        event.preventDefault();
        setActive(event.key === "Home" ? 0 : count - 1);
        break;
      case "Enter":
        // never the form's own submit from here: choosing an option does that
        event.preventDefault();
        if (!popup.hidden && active >= 0 && shown[active]) choose(shown[active]);
        break;
      case "Escape":
        if (popup.hidden) return;
        event.preventDefault();
        close(true);
        input.select();
        break;
      default:
    }
  });
  // a press on an option keeps the focus in the box, so blur does not close it first
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    event.preventDefault(); // the popup is inside the label, whose click would reopen it
    const item = event.target.closest(".combo-option");
    const option = item && options.find((o) => o.id === item.id);
    if (option) choose(option);
  });
  list.addEventListener("mousemove", (event) => {
    const item = event.target.closest(".combo-option");
    const index = item ? Array.prototype.indexOf.call(list.children, item) : -1;
    if (index >= 0 && index !== active) setActive(index);
  });
});

// A <select multiple data-multicombo> (the repositories of a group, in the tab bar's forms)
// becomes a box to type in with the picked options listed above it, each with a button that
// takes it out. Typing narrows the list under the box to the options with every typed word in
// them; the mouse, or the arrow keys and Enter, pick or unpick one, and the list stays open for
// the next. Backspace in an empty box takes out the last one picked. The select stays in the form
// (hidden) and is what is sent; without JavaScript it is the plain multiple select. The tab bar
// is swapped after a drag, so the new one's selects are made boxes too (multiCombos).
let multiComboCount = 0;
const multiCombo = (select) => {
  if (select.dataset.multicomboReady) return;
  select.dataset.multicomboReady = "1";
  const id = `mcombo-${++multiComboCount}`;
  const options = Array.from(select.options).map((option, index) => ({
    option,
    value: option.value,
    text: option.textContent.trim(),
    meta: option.dataset.projects || "",
    id: `${id}-${index}`,
  }));

  const box = document.createElement("div");
  box.className = "mcombo";
  const chips = document.createElement("ul");
  chips.className = "mcombo-chips";
  chips.setAttribute("aria-label", "Picked");
  const input = document.createElement("input");
  input.type = "text";
  input.id = `${id}-input`;
  input.className = "mcombo-input";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("aria-controls", `${id}-list`);
  const described = select.getAttribute("aria-describedby");
  if (described) input.setAttribute("aria-describedby", described);
  if (select.dataset.comboboxPlaceholder) input.placeholder = select.dataset.comboboxPlaceholder;
  const popup = document.createElement("div");
  popup.className = "combo-popup mcombo-popup";
  popup.hidden = true;
  const list = document.createElement("ul");
  list.id = `${id}-list`;
  list.className = "combo-list";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-multiselectable", "true");
  const empty = document.createElement("p");
  empty.className = "combo-empty";
  empty.textContent = "Nothing matches.";
  empty.hidden = true;
  const status = document.createElement("span");
  status.className = "sr-only";
  status.setAttribute("aria-live", "polite");
  popup.append(list, empty);
  box.append(chips, input, popup, status);
  select.hidden = true;
  select.tabIndex = -1;
  select.after(box);
  const label = select.id && select.form?.querySelector(`label[for="${select.id}"]`);
  if (label) label.htmlFor = input.id;

  let shown = [];
  let active = -1;
  let words = [];

  const drawChips = () => {
    chips.replaceChildren(
      ...options
        .filter((o) => o.option.selected)
        .map((o) => {
          const chip = document.createElement("li");
          chip.className = "mcombo-chip";
          const name = document.createElement("span");
          name.textContent = o.text;
          name.title = o.meta ? `${o.text} (${o.meta})` : o.text;
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "mcombo-remove";
          remove.dataset.value = o.value;
          remove.setAttribute("aria-label", `Take out ${o.text}`);
          remove.textContent = "×";
          chip.append(name, remove);
          return chip;
        }),
    );
    chips.hidden = chips.children.length === 0;
  };

  const render = (o) => {
    const item = document.createElement("li");
    item.id = o.id;
    item.className = "combo-option";
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", String(o.option.selected));
    const text = document.createElement("span");
    text.className = "mcombo-text";
    const slash = o.text.lastIndexOf("/");
    if (slash > 0) {
      const owner = document.createElement("span");
      owner.className = "combo-owner";
      owner.append(comboMarked(o.text.slice(0, slash + 1), words));
      const name = document.createElement("span");
      name.className = "combo-name";
      name.append(comboMarked(o.text.slice(slash + 1), words));
      text.append(owner, name);
    } else {
      text.append(comboMarked(o.text, words));
    }
    item.append(text);
    if (o.meta) {
      const meta = document.createElement("span");
      meta.className = "mcombo-meta";
      meta.append(comboMarked(o.meta, words));
      item.append(meta);
    }
    return item;
  };

  const setActive = (index) => {
    const items = list.children;
    if (active >= 0 && items[active]) items[active].classList.remove("is-active");
    active = index;
    if (active >= 0 && items[active]) {
      items[active].classList.add("is-active");
      items[active].scrollIntoView({ block: "nearest" });
      input.setAttribute("aria-activedescendant", items[active].id);
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  };

  // Every typed word in the repository's name or its projects' names; those with them all in the
  // repository's own name (after the last "/") first
  const filter = () => {
    words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    const haystack = (o) => `${o.text} ${o.meta}`.toLowerCase();
    const name = (o) => o.text.slice(o.text.lastIndexOf("/") + 1).toLowerCase();
    const found = options.filter((o) => words.every((word) => haystack(o).includes(word)));
    const inName = (o) => words.every((word) => name(o).includes(word));
    shown = words.length ? [...found.filter(inName), ...found.filter((o) => !inName(o))] : options.slice();
    list.replaceChildren(...shown.map(render));
    empty.hidden = shown.length > 0;
    status.textContent = words.length ? `${shown.length} ${shown.length === 1 ? "match" : "matches"}` : "";
    setActive(words.length && shown.length ? 0 : -1);
  };

  const open = () => {
    if (!popup.hidden) return;
    popup.hidden = false;
    box.classList.add("is-open");
    input.setAttribute("aria-expanded", "true");
    filter();
  };
  const close = () => {
    popup.hidden = true;
    box.classList.remove("is-open");
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    status.textContent = "";
  };
  let quiet = false; // a focus that should not open the list
  const toggle = (o, { list: keepList = true } = {}) => {
    o.option.selected = !o.option.selected;
    drawChips();
    status.textContent = `${o.text} ${o.option.selected ? "added" : "taken out"}`;
    if (input.value) {
      input.value = "";
      filter();
    } else {
      const item = document.getElementById(o.id);
      if (item) item.setAttribute("aria-selected", String(o.option.selected));
    }
    quiet = !keepList;
    input.focus();
    quiet = false;
  };

  input.addEventListener("focus", () => {
    if (!quiet) open();
  });
  input.addEventListener("click", open);
  input.addEventListener("input", () => {
    if (popup.hidden) open();
    else filter();
  });
  input.addEventListener("blur", () => {
    close();
    input.value = "";
  });
  input.addEventListener("keydown", (event) => {
    const count = shown.length;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        if (popup.hidden) return open();
        if (count) setActive(active < count - 1 ? active + 1 : 0);
        break;
      case "ArrowUp":
        event.preventDefault();
        if (popup.hidden) return open();
        if (count) setActive(active > 0 ? active - 1 : count - 1);
        break;
      case "Enter":
        // picking, never sending the form, while the list is open
        if (popup.hidden) return;
        event.preventDefault();
        if (active >= 0 && shown[active]) toggle(shown[active]);
        break;
      case "Escape":
        if (popup.hidden) return;
        event.preventDefault();
        event.stopPropagation(); // the panel around it stays open
        close();
        break;
      case "Backspace": {
        if (input.value) return;
        const last = options.filter((o) => o.option.selected).pop();
        if (last) toggle(last);
        break;
      }
      default:
    }
  });
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    event.preventDefault();
    const item = event.target.closest(".combo-option");
    const o = item && options.find((x) => x.id === item.id);
    if (o) toggle(o);
  });
  list.addEventListener("mousemove", (event) => {
    const item = event.target.closest(".combo-option");
    const index = item ? Array.prototype.indexOf.call(list.children, item) : -1;
    if (index >= 0 && index !== active) setActive(index);
  });
  chips.addEventListener("click", (event) => {
    const button = event.target.closest(".mcombo-remove");
    const o = button && options.find((x) => x.value === button.dataset.value);
    if (o && o.option.selected) toggle(o, { list: false });
  });
  drawChips();
};
const multiCombos = (root) => root.querySelectorAll("select[data-multicombo]").forEach(multiCombo);
multiCombos(document);

// The tab bar over the pull request lists (hometabs) can be arranged by dragging: a tab along
// the bar or a row in the caret's panel, to another place among the shown tabs, or into the
// panel's Hidden list (or a hidden one out of it). The bar's tabs are dragged with a mouse or a
// pen; on a touch screen the bar scrolls, and the panel's grips drag instead. A drop posts the
// new order of the shown tabs to /tabs/ as the panel's buttons do, and the answer, the tab bar
// rendered afresh, is swapped in. Without JavaScript the panel's buttons do all of it.
(() => {
  const SLOP = 6; // pixels the pointer moves before a press becomes a drag
  let drag = null;
  let justDragged = false;

  const barOf = (element) => element.closest("[data-tabbar]");
  const shownIds = (bar) =>
    [...bar.querySelectorAll('nav[data-tab-zone="shown"] > [data-tab]')].map((t) => t.dataset.tab);

  function markFor(zone) {
    const mark = document.createElement(zone.tagName === "OL" ? "li" : "span");
    mark.className = "tab-mark";
    mark.setAttribute("aria-hidden", "true");
    return mark;
  }

  function place(zone, x, y) {
    if (drag.zone !== zone) {
      drag.mark.remove();
      drag.mark = markFor(zone);
      drag.zone = zone;
    }
    const across = zone.dataset.axis === "x";
    let before = null;
    for (const item of zone.querySelectorAll(":scope > [data-tab]")) {
      if (item === drag.item) continue;
      const box = item.getBoundingClientRect();
      if ((across ? x : y) < (across ? box.left + box.width / 2 : box.top + box.height / 2)) {
        before = item;
        break;
      }
    }
    if (drag.mark.nextSibling !== before || drag.mark.parentNode !== zone) {
      zone.insertBefore(drag.mark, before);
    }
  }

  function begin() {
    drag.started = true;
    drag.item.classList.add("tab-dragging");
    drag.bar.classList.add("is-dragging");
    document.body.classList.add("tab-drag-active");
    drag.ghost = document.createElement("div");
    drag.ghost.className = "tab-ghost";
    drag.ghost.textContent = drag.item.dataset.label || drag.id;
    document.body.append(drag.ghost);
    const menu = drag.bar.querySelector("[data-tab-menu]");
    if (menu) menu.open = true; // so the Hidden list is there to drop on
  }

  function end() {
    if (!drag) return;
    drag.item.classList.remove("tab-dragging");
    drag.bar.classList.remove("is-dragging");
    document.body.classList.remove("tab-drag-active");
    drag.ghost?.remove();
    drag.mark?.remove();
    drag = null;
  }

  function order() {
    const ids = shownIds(drag.bar).filter((id) => id !== drag.id);
    if (drag.zone.dataset.tabZone === "hidden") return ids;
    let at = 0;
    for (const child of drag.zone.children) {
      if (child === drag.mark) break;
      if (child.dataset.tab && child.dataset.tab !== drag.id) at += 1;
    }
    ids.splice(at, 0, drag.id);
    return ids;
  }

  // The menu of the selected tab (.tab-own: Your projects' or Repos) follows that tab about,
  // within a bar or into the one a save answers with, which does not have it
  function keepOwn(bar, into = bar) {
    const menu = bar.querySelector(".tab-own");
    if (menu) into.querySelector("nav > .here")?.after(menu);
  }

  async function save(bar, ids) {
    const menu = bar.querySelector("[data-tab-menu]");
    const body = new FormData();
    body.set("csrfmiddlewaretoken", bar.querySelector("input[name=csrfmiddlewaretoken]").value);
    body.set("op", "order");
    body.set("order", ids.join(","));
    body.set("current", bar.dataset.current || "");
    body.set("next", bar.dataset.next || "/");
    try {
      const response = await fetch("/tabs/", {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: { "X-Requested-With": "fetch" },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const fresh = page.querySelector("[data-tabbar]");
      if (!fresh) throw new Error("no tab bar in the answer");
      const freshMenu = fresh.querySelector("[data-tab-menu]");
      if (freshMenu && menu) freshMenu.open = menu.open;
      keepOwn(bar, fresh);
      bar.replaceWith(document.adoptNode(fresh));
      multiCombos(fresh);
    } catch {
      window.location.reload(); // the page as the server has it, whatever happened
    }
  }

  document.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || drag) return;
    const item = event.target.closest("[data-tab-zone] > [data-tab]");
    if (!item || !barOf(item)) return;
    if (event.target.closest("button, input, select, summary")) return;
    if (event.pointerType === "touch" && !event.target.closest(".tab-grip")) return;
    drag = {
      item,
      bar: barOf(item),
      id: item.dataset.tab,
      x: event.clientX,
      y: event.clientY,
      pointer: event.pointerId,
      started: false,
      zone: null,
      mark: document.createElement("span"),
    };
  });

  document.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointer) return;
    if (!drag.started) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < SLOP) return;
      begin();
    }
    event.preventDefault();
    drag.ghost.style.left = `${event.clientX}px`;
    drag.ghost.style.top = `${event.clientY}px`;
    const under = document.elementFromPoint(event.clientX, event.clientY);
    const zone = under?.closest("[data-tab-zone]");
    if (zone && barOf(zone) === drag.bar) place(zone, event.clientX, event.clientY);
  });

  document.addEventListener("pointerup", (event) => {
    if (!drag || event.pointerId !== drag.pointer) return;
    if (!drag.started || !drag.zone) {
      const started = drag.started;
      end();
      if (started) {
        justDragged = true;
        setTimeout(() => {
          justDragged = false;
        }, 0);
      }
      return;
    }
    const bar = drag.bar;
    const before = shownIds(bar);
    const ids = order();
    if (drag.zone === drag.item.parentElement) drag.zone.insertBefore(drag.item, drag.mark);
    keepOwn(bar);
    end();
    justDragged = true;
    setTimeout(() => {
      justDragged = false;
    }, 0);
    if (ids.length && ids.join(",") !== before.join(",")) save(bar, ids);
  });

  document.addEventListener("pointercancel", end);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && drag) end();
  });
  // A link is draggable by the browser itself, which would take the pointer away
  document.addEventListener("dragstart", (event) => {
    if (event.target instanceof Element && barOf(event.target)) event.preventDefault();
  });
  // The click that ends a drag does not follow the tab's link
  document.addEventListener(
    "click",
    (event) => {
      if (!justDragged) return;
      justDragged = false;
      event.preventDefault();
      event.stopPropagation();
    },
    true,
  );
})();

// The menu of the selected tab (.tab-own: Your projects' or Repos) hangs from the start of the tab
// bar (app.css). The tab may be anywhere along the row, so the open panel is put under it, kept
// within the window. On arrival the row is scrolled to have the menu's button in view. Without
// JavaScript the panel opens at the bar's left edge.
(() => {
  const place = () => {
    const menu = document.querySelector("details.tab-own[open]");
    if (!menu) return;
    const panel = menu.querySelector(".tab-panel");
    const tab = menu.previousElementSibling.getBoundingClientRect();
    const room = document.documentElement.clientWidth - 12 - panel.offsetWidth;
    const left = Math.max(12, Math.min(tab.left, room));
    panel.style.left = `${left - menu.closest("[data-tabbar]").getBoundingClientRect().left}px`;
  };
  document.addEventListener("toggle", place, true); // toggle does not bubble
  document.addEventListener("scroll", place, true); // the tab row scrolls sideways
  window.addEventListener("resize", place);
  const menu = document.querySelector("details.tab-own");
  if (!menu) return;
  const row = menu.closest("nav");
  const past = menu.getBoundingClientRect().right - row.getBoundingClientRect().right;
  if (past > 0) row.scrollLeft += past;
  place(); // one that arrives open (with something to say)
})();

// A panel that would run past the bottom of the window is shortened to end inside it, so that it
// scrolls and the Save at its foot stays in sight. In the group forms, a repository two projects
// share has a "leave out" box under each: they are ticked together, and each summary counts its
// own. Delegated, so both keep working after the tab bar is swapped.
(() => {
  document.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!(menu instanceof HTMLDetailsElement) || !menu.classList.contains("tab-pop") || !menu.open) return;
    const panel = menu.querySelector(".tab-panel");
    panel.style.maxHeight = "";
    const room = window.innerHeight - panel.getBoundingClientRect().top - 8;
    if (room < panel.offsetHeight) panel.style.maxHeight = `${Math.max(260, room)}px`;
  }, true);
  document.addEventListener("change", (event) => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || !box.name.startsWith("exclude:")) return;
    const form = box.closest(".tab-group-form");
    if (!form) return;
    form.querySelectorAll('input[name^="exclude:"]').forEach((other) => {
      if (other.value === box.value) other.checked = box.checked;
    });
    form.querySelectorAll(".tab-leave-out").forEach((list) => {
      const out = list.querySelectorAll("input:checked").length;
      list.querySelector("[data-left-out]").textContent = out ? `(${out} left out)` : "";
    });
  });
})();
