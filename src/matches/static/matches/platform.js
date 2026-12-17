// All views and submissions remain accessible through ordinary links and forms.
for (const box of document.querySelectorAll(".password")) {
  const password = box.querySelector("input");
  const toggle = box.querySelector("button");
  if (!password || !toggle) continue;
  toggle.hidden = false;
  toggle.addEventListener("click", () => {
    const show = password.type === "password";
    password.type = show ? "text" : "password";
    toggle.setAttribute("aria-label", show ? "隐藏口令" : "显示口令");
  });
}

const sections = document.querySelector(".sections");
if (sections) {
  const links = Array.from(sections.querySelectorAll("a"));
  function selectSection() {
    const active = links.find(link => link.hash === location.hash) || links[0];
    for (const link of links) {
      document.getElementById(link.hash.slice(1)).hidden = link !== active;
      if (link === active) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    }
  }
  selectSection();
  window.addEventListener("hashchange", selectSection);
  document.querySelectorAll('a[href^="#"]').forEach(link => {
    if (!links.some(tab => tab.hash === link.hash)) return;
    link.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (location.hash !== link.hash) history.pushState(null, "", link.hash);
      selectSection();
      if (!sections.contains(link)) {
        links.find(tab => tab.hash === link.hash).focus();
        sections.scrollIntoView({block: "nearest"});
      }
    });
  });
}

for (const filter of document.querySelectorAll(".fixture-filter")) {
  const board = filter.closest(".board");
  const checkbox = filter.querySelector("input");
  const items = board.querySelectorAll(".fixture");
  function filterFixtures() {
    let visible = 0;
    for (const item of items) {
      item.hidden = checkbox.checked && !item.hasAttribute("data-match");
      if (!item.hidden) visible++;
    }
    board.querySelector(".empty").hidden = visible > 0;
  }
  filter.hidden = false;
  checkbox.addEventListener("change", filterFixtures);
  filterFixtures();
}

const dialog = document.getElementById("confirmation");
if (dialog && dialog.showModal) {
  let pending;
  for (const form of document.querySelectorAll("form[data-confirm]")) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      pending = form;
      dialog.querySelector("h2").textContent = "确认" + form.querySelector("button").textContent + "？";
      dialog.querySelector("p").textContent = form.dataset.confirm;
      dialog.returnValue = "cancel";
      dialog.showModal();
    });
  }
  dialog.addEventListener("close", () => {
    // The original validated form includes the CSRF token and all POST values.
    if (dialog.returnValue === "publish") pending.submit();
  });
}

const winner = document.querySelector("#id_winner_id");
const loser = document.querySelector("#id_loser_id");
if (winner && loser) {
  for (const [field, other] of [[winner, loser], [loser, winner]]) {
    field.addEventListener("change", () => {
      const opponent = Array.from(other.options).find(option => option.value && option.value !== field.value);
      other.value = field.value && opponent ? opponent.value : "";
    });
  }
}

const first = document.querySelector("#id_player_a");
const second = document.querySelector("#id_player_b");
if (first && second) {
  function updatePair() {
    for (const [field, other] of [[first, second], [second, first]]) {
      for (const option of field.options) option.disabled = !!option.value && option.value === other.value;
    }
  }
  first.addEventListener("change", updatePair);
  second.addEventListener("change", updatePair);
  updatePair();
}
