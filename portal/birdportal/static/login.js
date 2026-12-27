"use strict";
// An invitation's temporary login is after the # of its link. Move it into the form, and out of the address bar and history.
if (location.hash.length > 1) {
  const [name, password = ""] = location.hash.slice(1).split(".", 2);
  document.querySelector("[name=name]").value = name;
  document.querySelector("[name=password]").value = password;
  history.replaceState(null, "", location.pathname);
}
