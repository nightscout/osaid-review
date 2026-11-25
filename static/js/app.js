// The local user switcher submits as soon as a user is chosen. Without JavaScript, the Switch button does it.
document.querySelectorAll("form[data-autosubmit] select").forEach((select) => {
  select.addEventListener("change", () => select.form.requestSubmit());
});
