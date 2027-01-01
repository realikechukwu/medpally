// The phone menu. The browser handles focus, Escape and the back gesture.
const menu = document.getElementById("menu");

document.getElementById("menu-open").addEventListener("click", () => menu.showModal());

// Otherwise going back to this page can restore it with the menu still open.
menu.addEventListener("click", (event) => {
  if (event.target.closest("a")) menu.close();
});
