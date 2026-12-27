"use strict";
const text = document.getElementById("text"), copy = document.getElementById("copy"), share = document.getElementById("share");
copy.onclick = async () => {
  try { await navigator.clipboard.writeText(text.value); copy.textContent = "Copied"; }
  catch { text.focus(); text.select(); }
};
share.hidden = !navigator.share;
share.onclick = () => navigator.share({ text: text.value }).catch(() => { /* closed without sharing */ });
