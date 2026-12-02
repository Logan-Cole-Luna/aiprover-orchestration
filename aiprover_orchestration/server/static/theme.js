// Color theme: a link's ?theme= (trace pages run in a sandbox without storage),
// then the viewer's choice in the picker, then the system's setting (dark or
// white). The picker has the id "theme", links marked data-keep-theme carry the
// theme to the next page, and images marked data-themed-image come in one
// version per theme.
// A trace page's link with the id "home" leads to the landing page when the
// server serves the page, and is removed from a page opened from an export.
const THEMES = ["white", "warm", "dark"];
const QUERY = new URLSearchParams(location.search);
const SERVED = location.protocol.startsWith("http") && location.pathname.startsWith("/api/runs/");

function savedTheme() {
  try { return localStorage.getItem("aiprover-theme"); } catch { return null; }
}

// Only a choice in the picker (`chosen`) is kept, so that until then the theme
// follows the system's setting on every visit.
function setTheme(name, chosen = false) {
  document.documentElement.dataset.theme = name;
  if (chosen) try { localStorage.setItem("aiprover-theme", name); } catch {}
  if (QUERY.has("theme")) {
    const address = new URL(location.href);
    address.searchParams.set("theme", name);
    try { history.replaceState(null, "", address); } catch {}
  }
  for (const link of document.querySelectorAll("a[data-keep-theme]")) {
    link.href = themed(link.getAttribute("href"));
  }
  for (const image of document.querySelectorAll("img[data-themed-image]")) {
    image.src = `/static/guide/${name}/${image.dataset.themedImage}`;
  }
}

function themed(href) {
  return `${href.split("?")[0]}?theme=${document.documentElement.dataset.theme}`;
}

setTheme([QUERY.get("theme"), savedTheme()]
  .find(name => THEMES.includes(name)) || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "white"));

// The page of projects last opened, /dev or /user, so that links marked
// data-projects (with an optional fragment as their value) on the landing
// page and the guide return to it rather than always to /user.
const PROJECTS_PAGES = ["/dev", "/user"];
const openedPage = location.pathname.replace(/\/+$/, "");
if (PROJECTS_PAGES.includes(openedPage)) try { localStorage.setItem("aiprover-projects", openedPage); } catch {}

function projectsPage() {
  try {
    const saved = localStorage.getItem("aiprover-projects");
    return PROJECTS_PAGES.includes(saved) ? saved : "/user";
  } catch { return "/user"; }
}

document.addEventListener("DOMContentLoaded", () => {
  for (const link of document.querySelectorAll("a[data-projects]")) {
    link.href = projectsPage() + link.dataset.projects;
  }
  const home = document.getElementById("home");
  if (home && SERVED) home.setAttribute("href", "/");
  else home?.remove();
  const picker = document.getElementById("theme");
  if (!picker) return;
  picker.innerHTML = THEMES.map(name =>
    `<option value="${name}">${name[0].toUpperCase() + name.slice(1)}</option>`).join("");
  picker.value = document.documentElement.dataset.theme;
  picker.onchange = () => setTheme(picker.value, true);
  setTheme(picker.value);
});
