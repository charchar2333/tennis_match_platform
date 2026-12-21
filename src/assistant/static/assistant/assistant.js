// Progressive enhancement for AI Assistant Workspace & Draft Review (CSP compliant).
const questionInput = document.getElementById("id_question");
if (questionInput) {
  for (const btn of document.querySelectorAll(".quick-prompt-btn")) {
    btn.addEventListener("click", () => {
      const promptText = btn.dataset.prompt || btn.textContent.trim();
      questionInput.value = promptText;
      questionInput.focus();
    });
  }
}

for (const trigger of document.querySelectorAll("[data-select-all]")) {
  trigger.addEventListener("click", () => {
    const checked = trigger.dataset.selectAll === "true";
    for (const box of document.querySelectorAll(".draft-proposal-checkbox")) {
      box.checked = checked;
    }
  });
}
