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
