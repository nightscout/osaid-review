// A form marked data-autosubmit submits as soon as a select or checkbox in it changes (the local
// user switcher, the pull request filters). Without JavaScript, the form's own button does it.
document.querySelectorAll("form[data-autosubmit]").forEach((form) => {
  form.querySelectorAll("select, input[type=checkbox]").forEach((control) => {
    control.addEventListener("change", () => form.requestSubmit());
  });
});
