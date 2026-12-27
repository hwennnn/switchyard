// Replay the Atlas example in the page. No requests or local processes.
const diagram = document.querySelector(".routing")
const request = diagram.querySelector(".route-request")
const result = diagram.querySelector(".route-result")
const branches = request.querySelectorAll("button[data-branch]")
const reverse = result.querySelector("[data-reverse]")
const stop = result.querySelector("[data-stop]")
let selected = "login"
let first = "login"
let stopped = false

function portFor(branch) {
  return first === branch ? 41000 : 41001
}

function showRoute() {
  diagram.dataset.selected = selected
  diagram.classList.toggle("login-stopped", stopped)
  for (const button of branches) {
    const branch = button.dataset.branch
    const row = diagram.querySelector(`.destinations .to-${branch}`)
    row.querySelector("code").textContent = stopped && branch === "login"
      ? "Stopped" : `127.0.0.1:${portFor(branch)}`
    button.setAttribute("aria-pressed", String(selected === branch))
    if (selected === branch) {
      request.querySelector("b").textContent = row.querySelector("samp").textContent
    }
  }

  const missing = stopped && selected === "login"
  const name = selected === "login" ? "Login" : "Search"
  const explanation = result.querySelector("span")
  result.querySelector("strong").textContent = missing ? "502 Bad Gateway" : `200 OK · ${name}`
  if (missing) {
    explanation.textContent = "Login has no running server. Try Search."
  } else if (stopped) {
    explanation.textContent = `Search still answers on ${portFor(selected)} after Login stops.`
  } else if (first === selected) {
    explanation.textContent = `${name} started first and got its preferred port, 41000.`
  } else {
    explanation.textContent = `The first server took 41000, so ${name} got 41001.`
  }
  stop.textContent = stopped ? "Reset demo" : "Stop Login"
  reverse.disabled = stopped
}

for (const button of branches) {
  button.addEventListener("click", () => {
    selected = button.dataset.branch
    showRoute()
  })
}
reverse.addEventListener("click", () => {
  first = first === "login" ? "search" : "login"
  showRoute()
})
stop.addEventListener("click", () => {
  stopped = !stopped
  if (!stopped) {
    first = "login"
    selected = "login"
  }
  showRoute()
})
showRoute()
request.hidden = false
result.hidden = false
