const strip = document.getElementById("strip");
const shot = document.getElementById("shot");
const note = document.getElementById("look-note");
const load = (key) => Object.assign(new Image(), { src: `img/look-${key}.webp` });

strip.hidden = false;
strip.addEventListener("pointerover", (e) => {
  const input = e.target.closest("label")?.querySelector("input");
  if (input) load(input.value);
});

async function show(input) {
  note.textContent = input.dataset.note;
  const next = load(input.value);
  try {
    await next.decode();
  } catch {
    note.textContent = "This look did not load. Check your connection and pick it again.";
    return;
  }
  // A slower, older pick must not replace the current one.
  if (input.checked) shot.src = next.src;
}
strip.addEventListener("change", (e) => show(e.target));

// Browsers can restore an earlier pick when the page reloads.
const picked = strip.querySelector("input:checked");
if (picked && picked.value !== "original") show(picked);
