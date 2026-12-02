// CNIC boxes (any input named "cnic" or "<prefix>-cnic"): digits only, at most 13, shown as 35202-1234567-1.
(function () {
  "use strict";
  var SELECTOR = 'input[name="cnic"], input[name$="-cnic"]';

  function format(digits) {
    var out = digits.slice(0, 5);
    if (digits.length > 5) out += "-" + digits.slice(5, 12);
    if (digits.length > 12) out += "-" + digits.slice(12);
    return out;
  }

  function prepare(root) {
    root.querySelectorAll(SELECTOR).forEach(function (el) {
      el.setAttribute("maxlength", "15");
      el.setAttribute("inputmode", "numeric");
      el.setAttribute("autocomplete", "off");
      el.setAttribute("placeholder", "35202-1234567-1");
      if (el.value) el.value = format(el.value.replace(/\D/g, "").slice(0, 13));
    });
  }

  document.addEventListener("input", function (event) {
    var el = event.target;
    if (!el.matches || !el.matches(SELECTOR)) return;
    var caret = el.selectionStart || 0;
    var digitsBefore = el.value.slice(0, caret).replace(/\D/g, "").length;
    var value = format(el.value.replace(/\D/g, "").slice(0, 13));
    if (value === el.value) return;
    el.value = value;
    // Keep the caret after the same number of digits it followed before.
    var pos = 0;
    for (var seen = 0; pos < value.length && seen < digitsBefore; pos++) if (/\d/.test(value[pos])) seen++;
    el.setSelectionRange(pos, pos);
  });

  document.addEventListener("DOMContentLoaded", function () { prepare(document); });
  document.addEventListener("htmx:load", function (event) { prepare(event.target); });
})();
