for (const chip of document.querySelectorAll("[data-quick-prompt]")) {
  chip.addEventListener("click", () => {
    const input = document.getElementById("id_question");
    if (!input) return;
    input.value = chip.dataset.quickPrompt;
    input.focus();
  });
}

for (const toggleAll of document.querySelectorAll("[data-select-all]")) {
  toggleAll.addEventListener("click", () => {
    const form = toggleAll.closest("form");
    if (!form) return;
    const boxes = Array.from(form.querySelectorAll('input[name="selected_indices"]'));
    const shouldCheck = boxes.some(box => !box.checked);
    for (const box of boxes) box.checked = shouldCheck;
  });
}
