"use strict";
// The invite's code and the viewer's name are after the # of the link. Move them into the form, and out of the address bar and history.
if (location.hash.length > 1) {
  const [token, name = ""] = location.hash.slice(1).split(".", 2);
  document.getElementById("token").value = token;
  // Shown so that the viewer knows what to sign in with on another device, and for the browser's password manager.
  try { document.getElementById("name").value = decodeURIComponent(name); } catch { /* a cut-off link */ }
  history.replaceState(null, "", location.pathname);
}
