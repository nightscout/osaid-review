// A form marked data-autosubmit submits as soon as a select or checkbox in it changes (the local
// user switcher, the pull request filters). Without JavaScript, the form's own button does it.
document.querySelectorAll("form[data-autosubmit]").forEach((form) => {
  form.querySelectorAll("select, input[type=checkbox]").forEach((control) => {
    control.addEventListener("change", () => form.requestSubmit());
  });
});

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

// While a run is active its page asks <status.json> every 20 seconds and rewrites the progress
// region from the answer (as text, never markup). When the state changes or the run is over, it
// fetches the page itself and swaps the main content in, so the result appears without a reload.
// Each check can cost the server GitHub API calls, so nothing is asked while the page is hidden
// (another tab, a minimised window). When it is shown again it checks at once if the last check
// was more than 20 seconds ago, then carries on every 20 seconds. This is the only polling page.
(function followRun() {
  const INTERVAL = 20000;
  let timer = null;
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
    lastPoll = Date.now();
    try {
      const response = await fetch(root.dataset.runPoll, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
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

// The pull request lists' filter box narrows the list as the person types: the form is sent a
// moment after the last key (Enter sends it at once), and the box is given the focus back, with
// the cursor at the end, when the filtered page has loaded. Without JavaScript, Enter does it.
const listSearch = document.querySelector("input[data-list-search]");
if (listSearch && listSearch.form) {
  const KEEP_FOCUS = "list-search-focus";
  let sent = listSearch.value;
  let timer = null;
  const send = () => {
    window.clearTimeout(timer);
    if (listSearch.value === sent) return;
    sent = listSearch.value;
    try { sessionStorage.setItem(KEEP_FOCUS, "1"); } catch (e) { /* the box just loses focus */ }
    listSearch.form.requestSubmit();
  };
  listSearch.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(send, 350);
  });
  listSearch.addEventListener("search", send); // the browser's own clear button
  try {
    if (sessionStorage.getItem(KEEP_FOCUS)) {
      sessionStorage.removeItem(KEEP_FOCUS);
      listSearch.focus();
      listSearch.setSelectionRange(listSearch.value.length, listSearch.value.length);
    }
  } catch (e) { /* storage refused */ }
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
