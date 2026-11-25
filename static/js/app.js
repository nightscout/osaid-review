// A form marked data-autosubmit submits as soon as a select or checkbox in it changes (the local
// user switcher, the pull request filters). Without JavaScript, the form's own button does it.
document.querySelectorAll("form[data-autosubmit]").forEach((form) => {
  form.querySelectorAll("select, input[type=checkbox]").forEach((control) => {
    control.addEventListener("change", () => form.requestSubmit());
  });
});

// A pull request page draws a form for each strategy that can be started, and shows the selected
// one: choosing another strategy in the picker swaps the form (without JavaScript the picker's
// own button reloads the page with ?strategy=).
document.querySelectorAll("form[data-picker]").forEach((picker) => {
  const forms = () => document.querySelectorAll("form.strategy-form");
  const show = () => {
    const chosen = picker.querySelector("input[name=strategy]:checked");
    if (!chosen) return;
    forms().forEach((form) => {
      form.hidden = form.dataset.strategy !== chosen.value;
    });
    picker.querySelectorAll("label.opt").forEach((label) => {
      const radio = label.querySelector("input[name=strategy]");
      label.classList.toggle("sel", radio !== null && radio.checked);
    });
  };
  picker.querySelectorAll("input[name=strategy]").forEach((radio) => {
    radio.addEventListener("change", show);
  });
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

// A button with data-copy="#id" puts that element's text on the clipboard. Where the browser
// refuses (no permission, an address that is not secure), the text is selected instead and the
// note says to copy it by hand.
document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-copy]") : null;
  if (!button) return;
  const source = document.querySelector(button.dataset.copy);
  if (!source) return;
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
    selectText(source);
    say("Selected. Press Ctrl+C (Cmd+C on a Mac) to copy.", 6);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(source.textContent).then(() => say("Copied", 2), byHand);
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

// While a run is active its page asks <status.json> every 20 seconds and rewrites the progress
// region from the answer (as text, never markup). When the state changes or the run is over, it
// fetches the page itself and swaps the main content in, so the result appears without a reload.
(function followRun() {
  const INTERVAL = 20000;
  let timer = null;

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
    if (region()) timer = window.setInterval(poll, INTERVAL);
  };

  start();
  window.setInterval(tick, 1000);
})();
